"""On-demand map cache: instant cached reads, bounded requests and outage backoff."""
import json
import re
import threading
import time
import urllib.error
import urllib.request
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse


class TileCache:
    TTL = 7 * 24 * 3600
    LIMIT_BYTES = 128 * 1024 * 1024

    def __init__(self):
        self.lock = threading.RLock()
        self.slots = threading.BoundedSemaphore(3)
        self.inflight = {}
        self.failures = {}
        self.trim_at = {}

    def metadata(self, path):
        try:
            return json.loads(path.with_suffix('.json').read_text())
        except (OSError, ValueError):
            return {'expires':path.stat().st_mtime+self.TTL} if path.exists() else {}

    def cache_control(self, path):
        return 'private, max-age=' + str(max(0, int(self.metadata(path).get('expires',0)-time.time())))

    def get(self, path, request, online=True):
        cached = path.read_bytes() if path.exists() else None
        metadata = self.metadata(path)
        if cached is not None and metadata.get('expires',0)>time.time():
            return cached
        if not online:
            if cached is not None:return cached
            raise ConnectionError('Map connection offline')
        host = urlparse(request.full_url).netloc
        with self.lock:
            event = self.inflight.get(path)
            if event is None:
                if path.exists() and self.metadata(path).get('expires',0)>time.time():
                    return path.read_bytes()
                if self.failures.get(host,(0,0))[1]>time.monotonic() or not self.slots.acquire(blocking=False):
                    if cached is not None:return cached
                    raise ConnectionError('Map download waiting for connection')
                event = threading.Event()
                self.inflight[path] = event
                owner = True
            else:
                owner = False
        if cached is not None:
            if owner:
                threading.Thread(target=self._refresh, args=(path,request,metadata,event), daemon=True).start()
            return cached
        if owner:
            return self._refresh(path,request,metadata,event,raise_error=True)
        if event.wait(13) and path.exists():return path.read_bytes()
        raise ConnectionError('Map tile is not available yet')

    def _refresh(self, path, request, metadata, event, raise_error=False):
        host = urlparse(request.full_url).netloc
        try:
            if metadata.get('etag'):request.add_header('If-None-Match',metadata['etag'])
            if metadata.get('modified'):request.add_header('If-Modified-Since',metadata['modified'])
            try:
                with urllib.request.urlopen(request, timeout=10) as response:
                    headers = getattr(response,'headers',{})
                    content = response.read(2*1024*1024+1)
                if len(content)>2*1024*1024 or not content.startswith(b'\x89PNG\r\n\x1a\n'):
                    raise ValueError('Map provider did not return a valid PNG')
            except urllib.error.HTTPError as exc:
                if exc.code!=304 or not path.exists():raise
                headers = exc.headers
                content = path.read_bytes()
            policy = headers.get('Cache-Control','')
            expiry = self.expiry(headers)
            meta = {'expires':expiry, 'etag':headers.get('ETag',metadata.get('etag')),
                    'modified':headers.get('Last-Modified',metadata.get('modified'))}
            if 'no-store' not in policy.lower():
                path.parent.mkdir(parents=True,exist_ok=True)
                temp = path.with_suffix('.tmp');temp.write_bytes(content);temp.replace(path)
                temp = path.with_suffix('.json.tmp');temp.write_text(json.dumps(meta));temp.replace(path.with_suffix('.json'))
                root = path.parents[2]
                with self.lock:
                    trim = time.monotonic() >= self.trim_at.get(root,0)
                    if trim:self.trim_at[root]=time.monotonic()+600
                if trim:threading.Thread(target=self.trim,args=(root,),daemon=True).start()
            else:
                path.unlink(missing_ok=True)
                path.with_suffix('.json').unlink(missing_ok=True)
            with self.lock:
                prior=self.failures.get(host,(0,0,False))
                if not prior[2] or prior[1]<=time.monotonic():self.failures.pop(host,None)
            return content
        except Exception as exc:
            with self.lock:
                prior=self.failures.get(host,(0,0,False))
                count = prior[0]+1
                hard = prior[2] and prior[1]>time.monotonic()
                delay = min(120,4*2**min(count-1,5))
                if isinstance(exc,urllib.error.HTTPError) and exc.code in (429,503):
                    hard = True
                    value = exc.headers.get('Retry-After','')
                    try:delay=max(delay,float(value))
                    except ValueError:
                        try:delay=max(delay,parsedate_to_datetime(value).timestamp()-time.time())
                        except (ValueError,TypeError):pass
                until=time.monotonic()+delay
                if hard:until=max(until,prior[1])
                self.failures[host]=(count,until,hard)
            if raise_error:raise
        finally:
            with self.lock:
                self.inflight.pop(path,None)
                event.set()
                self.slots.release()

    def expiry(self, headers):
        now = time.time()
        policy = headers.get('Cache-Control','').lower()
        if 'no-cache' in policy or 'no-store' in policy:return now
        match = re.search(r'(?:^|,)\s*max-age=(\d+)',policy)
        if match:
            try:age=max(0,float(headers.get('Age','0')))
            except ValueError:age=0
            return now+max(0,int(match[1])-age)
        try:return parsedate_to_datetime(headers['Expires']).timestamp()
        except (KeyError,ValueError,TypeError):return now+self.TTL

    def trim(self, root):
        try:
            files = [(p.stat().st_mtime,p.stat().st_size,p) for p in root.glob('*/*/*.png')]
            total = sum(size for _,size,_ in files)
            if total <= self.LIMIT_BYTES:return
            for _,size,path in sorted(files):
                if total<=self.LIMIT_BYTES*.9:break
                path.resolve().relative_to(root.resolve())
                with self.lock:
                    if path in self.inflight:continue
                    path.unlink(missing_ok=True)
                    path.with_suffix('.json').unlink(missing_ok=True)
                total-=size
        except OSError:
            pass
