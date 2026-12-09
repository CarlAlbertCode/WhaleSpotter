"""One foreground AIS connection, with bounded persistence and local map deltas."""
import json
import threading
import time
import uuid
import zlib
import urllib.error
from datetime import datetime, timedelta, timezone

STREAM_BOUNDS = {'south':68.5, 'west':15.5, 'north':71.2, 'east':24.5}
SNAPSHOT_SECONDS = 180


def live_coverage(stream=False, snapshot_at=None, interval_seconds=SNAPSHOT_SECONDS,
                  scope='norway-open-ais'):
    return {'snapshotScope':scope, 'snapshotIntervalSeconds':interval_seconds,
            'snapshotAt':snapshot_at, 'streamBounds':dict(STREAM_BOUNDS) if stream else None}


class StreamResponse:
    """Decode gzip as chunks arrive; never wait for a large compressed read buffer."""
    def __init__(self, response):
        self.response = response
        self.decoder = zlib.decompressobj(16+zlib.MAX_WBITS) if getattr(response,'headers',{}).get('Content-Encoding')=='gzip' else None
        self.buffer = b''
        self.tail = b''
        self.wire_bytes = 0

    def __enter__(self):return self
    def __exit__(self,*args):self.response.close()

    def readline(self, limit):
        if self.decoder is None:return self.response.readline(limit)
        while b'\n' not in self.buffer and len(self.buffer)<limit:
            chunk = self.tail
            if not chunk:
                chunk = self.response.read1(8192)
                self.wire_bytes += len(chunk)
            if not chunk:break
            if self.decoder.eof:self.decoder=zlib.decompressobj(16+zlib.MAX_WBITS)
            self.buffer += self.decoder.decompress(chunk,limit-len(self.buffer))
            self.tail = self.decoder.unconsumed_tail or self.decoder.unused_data
        newline = self.buffer.find(b'\n')
        end = min(limit,newline+1 if newline>=0 else len(self.buffer))
        line,self.buffer = self.buffer[:end],self.buffer[end:]
        return line


class LiveAIS:
    LEASE_SECONDS = 35
    FLUSH_SECONDS = 1
    MAX_LINE_BYTES = 65536

    def __init__(self, backend, clock=time.monotonic):
        self.backend = backend
        self.clock = clock
        self.lock = threading.RLock()
        self.thread = None
        self.stop_event = threading.Event()
        self.lease_until = 0
        self.retry_at = 0
        self.failures = 0
        self.phase = 'idle'
        self.error = None
        self.received_at = None
        self.last_message = 0
        self.vessels = {}
        self.changed = {}
        self.epoch = uuid.uuid4().hex
        self.revision = 0
        self.messages = 0
        self.connections = 0
        self.added = 0
        self.pending = []
        self.last_flush = 0
        self.snapshot_thread = None
        self.snapshot_due = 0
        self.snapshot_at = None
        self.snapshot_count = 0
        self.snapshot_error = None
        self.cache_ready = False
        self.cache_thread = None
        self.flush_thread = None
        self.flush_retry_at = 0

    def touch(self):
        with self.lock:
            self.lease_until = self.clock() + self.LEASE_SECONDS
            if self.thread is None or not self.thread.is_alive():
                self.stop_event = threading.Event()
                self.phase = 'reconnecting' if self.clock() < self.retry_at else 'connecting'
                self.thread = threading.Thread(target=self._run, daemon=True, name='ais-live-stream')
                self.thread.start()

    def stop(self):
        with self.lock:
            self.lease_until = 0
            self.stop_event.set()
            self.phase = 'idle'

    def active(self):
        return not self.stop_event.is_set() and self.clock() < self.lease_until

    def healthy(self):
        with self.lock:
            return self.active() and self.phase == 'streaming' and self.clock()-self.last_message < 25

    def ingest(self, vessels, source, persist=True, update_mode=None):
        now = datetime.now(timezone.utc)
        lower = (now-timedelta(hours=24)).isoformat().replace('+00:00','Z')
        upper = (now+timedelta(minutes=5)).isoformat().replace('+00:00','Z')
        accepted = []
        with self.lock:
            for item in vessels:
                if not lower <= item['ts'] <= upper:
                    continue
                mode = update_mode or item.get('updateMode','snapshot')
                if (mode != 'stream' or not (STREAM_BOUNDS['south'] <= item['lat'] <= STREAM_BOUNDS['north']
                        and STREAM_BOUNDS['west'] <= item['lon'] <= STREAM_BOUNDS['east'])):
                    mode = 'snapshot'
                value = dict(item, source=source or item.get('source','Saved AIS'),
                             updateMode=mode)
                old = self.vessels.get(value['mmsi'])
                if old:
                    for key in ('length','callsign','destination','imo'):
                        if value.get(key) is None and old.get(key) is not None:
                            value[key] = old[key]
                    if old['ts'] > value['ts']:
                        value = dict(old, **{key:value[key] for key in
                            ('length','callsign','destination','imo') if value.get(key) is not None})
                    elif old['ts'] == value['ts'] and old.get('updateMode') == 'stream':
                        value['updateMode'] = 'stream'
                    if value['name'] == str(value['mmsi']):
                        value['name'] = old['name']
                if old == value:
                    continue
                self.revision += 1
                self.vessels[value['mmsi']] = value
                self.changed[value['mmsi']] = self.revision
                accepted.append(value)
            if persist:
                self.pending.extend(accepted)
                if len(self.pending) > 5000:
                    self.pending = list({v['mmsi']:v for v in self.pending}.values())
        return len(accepted)

    def flush(self):
        with self.lock:
            if not self.pending:
                return
            batch, self.pending = self.pending, []
        try:
            added = self.backend.persist_stream_positions(batch)
        except Exception:
            with self.lock:
                pending = batch + self.pending
                self.pending = list({v['mmsi']:v for v in pending}.values()) if len(pending)>5000 else pending
            raise
        with self.lock:
            self.added += added
            self.last_flush = self.clock()

    def flush_async(self, force=False):
        with self.lock:
            if (not self.pending or self.clock() < self.flush_retry_at or
                    (self.flush_thread and self.flush_thread.is_alive()) or
                    (not force and self.clock()-self.last_flush < self.FLUSH_SECONDS)):
                return
            self.last_flush = self.clock()
            self.flush_thread = threading.Thread(target=self._flush_pending, daemon=True, name='ais-save')
            self.flush_thread.start()

    def _flush_pending(self):
        try:
            while True:
                self.flush()
                with self.lock:
                    if self.active() or not self.pending:
                        return
        except Exception:
            with self.lock:
                self.flush_retry_at = self.clock() + 5

    def _load_cached(self):
        try:
            cached = self.backend.recent_live_positions()
            with self.lock:
                self.ingest(cached, None, persist=False)
                if not self.cache_ready and self.snapshot_at is None:
                    self.epoch = uuid.uuid4().hex
                self.cache_ready = True
        except Exception:
            pass

    def view(self, cursor=None):
        now = datetime.now(timezone.utc)
        cutoff = (now-timedelta(hours=24)).isoformat().replace('+00:00','Z')
        with self.lock:
            expired = [m for m,v in self.vessels.items() if v['ts'] < cutoff]
            for m in expired:
                del self.vessels[m]
                self.changed.pop(m, None)
            if expired:
                self.epoch = uuid.uuid4().hex
            previous = -1
            if isinstance(cursor, str):
                prefix, _, value = cursor.partition(':')
                if prefix == self.epoch and value.isdigit() and int(value) <= self.revision:
                    previous = int(value)
            vessels = [dict(v) for m,v in self.vessels.items() if self.changed[m] > previous]
            healthy = self.healthy()
            return {'vessels':vessels, 'delta':previous >= 0,
                    'complete':self.cache_ready or self.snapshot_at is not None,
                    'cursor':f'{self.epoch}:{self.revision}', 'total':len(self.vessels),
                    'captured':self.received_at, 'source':'BarentsWatch AIS',
                    'coverage':live_coverage(stream=True, snapshot_at=self.snapshot_at),
                    'offline':not healthy, 'cached':False, 'added':self.added,
                    'refreshAfterMs':1000, 'stream':{
                        'state':self.phase, 'connected':healthy, 'receivedAt':self.received_at,
                        'messages':self.messages, 'connections':self.connections,
                        'retryInSeconds':max(0, round(self.retry_at-self.clock())),
                        'error':self.error, 'snapshotAt':self.snapshot_at,
                        'snapshotCount':self.snapshot_count, 'snapshotError':self.snapshot_error,
                        'snapshotLoading':bool(self.snapshot_thread and self.snapshot_thread.is_alive())}}

    def defer(self, exc):
        self.failures += 1
        delay = min(120, 5 * 2**min(self.failures-1, 5))
        if isinstance(exc, urllib.error.HTTPError):
            if exc.code in (429,503):
                delay = self.backend.retry_after_seconds(exc.headers.get('Retry-After'))
            elif exc.code in (401,403):
                self.backend.invalidate_ais_token()
                delay = 60 if self.failures == 1 else 300
            error = f'HTTP {exc.code}'
        else:
            error = type(exc).__name__
        with self.lock:
            self.retry_at = self.clock() + delay
            self.phase, self.error = 'reconnecting', error

    def seed_if_due(self):
        with self.lock:
            if self.clock() < self.snapshot_due or (self.snapshot_thread and self.snapshot_thread.is_alive()):
                return
            self.snapshot_due = self.clock() + 120
            self.snapshot_thread = threading.Thread(target=self._seed, daemon=True, name='ais-latest')
            self.snapshot_thread.start()

    def _seed(self):
        try:
            data = self.backend.fetch_barentswatch()
            vessels, _ = self.backend.parse_barentswatch_positions(data)
            if self.active():
                self.ingest(vessels, 'BarentsWatch AIS', update_mode='snapshot')
                self.flush_async(force=True)
                with self.lock:
                    if not self.cache_ready and self.snapshot_at is None:
                        self.epoch = uuid.uuid4().hex
                    self.snapshot_at = datetime.now(timezone.utc).isoformat()
                    self.snapshot_count = len(vessels)
                    self.snapshot_error = None
                    self.snapshot_due = self.clock() + SNAPSHOT_SECONDS
        except Exception as exc:
            with self.lock:
                self.snapshot_error = f'HTTP {exc.code}' if isinstance(exc, urllib.error.HTTPError) else type(exc).__name__
            if isinstance(exc, urllib.error.HTTPError) and exc.code in (429,503):
                with self.lock:
                    self.snapshot_due = self.clock() + self.backend.retry_after_seconds(exc.headers.get('Retry-After'))

    def _run(self):
        try:
            if not self.cache_ready and not (self.cache_thread and self.cache_thread.is_alive()):
                self.cache_thread = threading.Thread(target=self._load_cached, daemon=True, name='ais-saved')
                self.cache_thread.start()
            while self.active():
                if self.clock() < self.retry_at:
                    self.stop_event.wait(min(1, self.retry_at-self.clock()))
                    continue
                try:
                    with self.lock:
                        self.phase, self.error = 'connecting', None
                    self.seed_if_due()
                    with self.backend.open_barentswatch_stream() as response:
                        with self.lock:
                            self.connections += 1
                        started = self.clock()
                        while self.active() and self.clock()-started < 45*60:
                            line = response.readline(self.MAX_LINE_BYTES+1)
                            if not self.active():
                                break
                            if not line:
                                raise ConnectionError('AIS stream ended')
                            if len(line) > self.MAX_LINE_BYTES:
                                raise ValueError('AIS message exceeded size limit')
                            if not line.strip():
                                continue
                            try:
                                record = json.loads(line)
                                if not isinstance(record, dict):
                                    continue
                                vessels, _ = self.backend.parse_barentswatch_positions([record])
                            except (ValueError,TypeError,KeyError):
                                continue
                            if not vessels:
                                continue
                            self.ingest(vessels, 'BarentsWatch AIS', update_mode='stream')
                            with self.lock:
                                self.received_at = datetime.now(timezone.utc).isoformat()
                                self.last_message = self.clock()
                                self.phase, self.error = 'streaming', None
                                self.messages += 1
                                if self.clock()-started >= 30:
                                    self.failures = 0
                            self.flush_async()
                            self.seed_if_due()
                except Exception as exc:
                    if self.active():
                        self.defer(exc)
                finally:
                    self.flush_async(force=True)
        finally:
            with self.lock:
                self.phase = 'idle'
