#!/usr/bin/env python3
"""Local AIS behaviour analysis for the Tromsø–Skjervøy area."""
import csv
import bisect
import gzip
import hmac
import io
import json
import math
import os
import re
import sqlite3
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import webbrowser
import zipfile
import zlib
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import predictive_model
from ais_stream import STREAM_BOUNDS, live_coverage

ROOT = Path(os.environ.get('WHALESPOTTER_ROOT') or Path(__file__).resolve().parent)


def apply_ais_settings(config):
    if not isinstance(config, dict):
        raise ValueError('Invalid local AIS settings')
    if config.get('mode') == 'public':
        os.environ.pop('BARENTSWATCH_CLIENT_ID', None)
        os.environ.pop('BARENTSWATCH_CLIENT_SECRET', None)
    elif config.get('mode') == 'barentswatch':
        os.environ['BARENTSWATCH_CLIENT_ID'] = config['clientId']
        os.environ['BARENTSWATCH_CLIENT_SECRET'] = config['clientSecret']


def load_environment():
    path = ROOT / '.env'
    if path.exists():
        for line in path.read_text(encoding='utf-8').splitlines():
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, value = line.split('=', 1)
            key = key.strip()
            if key not in ('BARENTSWATCH_CLIENT_ID', 'BARENTSWATCH_CLIENT_SECRET'):
                continue
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
                value = value[1:-1]
            os.environ.setdefault(key, value)
    try:
        apply_ais_settings(json.loads((ROOT/'data'/'ais_settings.json').read_text(encoding='utf-8')))
    except (OSError, ValueError, KeyError, TypeError):
        pass


load_environment()
DATA = ROOT / 'data'
DATA.mkdir(mode=0o700, exist_ok=True)
MAP_TILE_CACHE = DATA / 'map_tiles'
MAP_TILE_CACHE.mkdir(exist_ok=True)
DEPTH_TILE_CACHE = DATA / 'depth_tiles'
DEPTH_TILE_CACHE.mkdir(exist_ok=True)
OCEAN_CACHE = DATA / 'ocean_forecast'
OCEAN_CACHE.mkdir(exist_ok=True)
OCEAN_LOCK = threading.Lock()
OCEAN_COOLDOWN = {}
OCEAN_POINTS = {
    'skjervoy': (70.0600, 21.1300),
    'kvaenangen': (70.1000, 21.7000),
    'arnoya': (70.2450, 20.6500),
}
from tile_cache import TileCache
TILE_STORE = TileCache()
MAP_TILE_TTL = 7 * 24 * 3600
DB = DATA / 'positions.sqlite3'
FLEET_FILE = ROOT / 'fleet.json'
SIGHTINGS_FILE = DATA / 'sightings.json'
PREY_FILE = DATA / 'prey.json'
RESEARCH_FILE = DATA / 'research.json'
ENCOUNTER_MODEL_FILE = DATA / 'encounter_model.json'
EXCLUDED_FILE = DATA / 'excluded.json'
LIVE_POSITION_TTL = timedelta(hours=24)
LIVE_POLL_SECONDS = max(90, int(os.getenv('WHALESPOTTER_POLL_SECONDS', '120')))
FEED_STATUS = {'last_attempt': None, 'last_success': None, 'error': None, 'records': 0,
               'source': None, 'fallback_error': None}
CANDIDATE_TYPES = set(range(40, 50)) | set(range(60, 70))
LIVE_URL = 'https://kystdatahuset.kystverket.no/ws/api/ais/realtime/geojson'
BARENTSWATCH_TOKEN_URL = 'https://id.barentswatch.no/connect/token'
BARENTSWATCH_LIVE_URL = 'https://live.ais.barentswatch.no/live/v1/latest/combined'
BARENTSWATCH_STREAM_URL = 'https://live.ais.barentswatch.no/live/v1/combined'
AIS_FETCH_LOCK = threading.RLock()
AIS_TOKEN_LOCK = threading.RLock()
AIS_SERVICE_LOCK = threading.Lock()
LIVE_STREAM = None
STREAM_MAINTENANCE_AT = 0.0
STREAM_HISTORY_TIMES = {}
INTERNET_AVAILABLE = True
BARENTSWATCH_TOKEN = {'value': None, 'expires': 0.0}
PORTS = [(69.653, 18.973), (70.032, 20.970)]
BOUNDS = (69.45, 70.45, 18.35, 22.90)
LOCK = threading.RLock()
FORECAST_READY = threading.Event()
_LIVE_MAINTENANCE_LOCK = threading.Lock()
LAST_REQUEST = 0.0
LAST_PAYLOAD = None
AIS_COOLDOWN_UNTIL = 0.0


def retry_after_seconds(value, default=900):
    try:
        return max(60,min(3600,int(value)))
    except (TypeError,ValueError):
        try:
            return max(60,min(3600,int((parsedate_to_datetime(value)-
                     datetime.now(timezone.utc)).total_seconds())))
        except (TypeError,ValueError,OverflowError):
            return default


def connect():
    con = sqlite3.connect(DB, timeout=20)
    con.execute('PRAGMA journal_mode=WAL')
    con.execute('''CREATE TABLE IF NOT EXISTS positions (
        mmsi INTEGER NOT NULL, ts TEXT NOT NULL, lat REAL NOT NULL, lon REAL NOT NULL,
        speed REAL, vessel TEXT NOT NULL, kind TEXT NOT NULL, source TEXT NOT NULL,
        PRIMARY KEY(mmsi, ts))''')
    con.execute('CREATE INDEX IF NOT EXISTS ix_positions_ts ON positions(ts)')
    con.execute('''CREATE TABLE IF NOT EXISTS live_vessels (
        mmsi INTEGER PRIMARY KEY, ts TEXT NOT NULL, payload TEXT NOT NULL)''')
    con.execute('''CREATE TABLE IF NOT EXISTS vessel_meta (mmsi INTEGER PRIMARY KEY, ship_type INTEGER, length INTEGER, name TEXT NOT NULL, seen TEXT NOT NULL)''')
    con.execute('''CREATE TABLE IF NOT EXISTS priority_snapshots (
        generated_at TEXT PRIMARY KEY, source TEXT NOT NULL,
        evidence_type TEXT NOT NULL, areas_json TEXT NOT NULL)''')
    con.execute('''CREATE TABLE IF NOT EXISTS forecast_samples (
        issued_at TEXT NOT NULL, area TEXT NOT NULL, horizon_hours INTEGER NOT NULL,
        features_json TEXT NOT NULL, target INTEGER,
        label_source TEXT, PRIMARY KEY(issued_at, area))''')
    con.execute('''CREATE TABLE IF NOT EXISTS maintenance_state (
        task TEXT PRIMARY KEY, completed_at TEXT NOT NULL)''')
    con.execute('''CREATE TABLE IF NOT EXISTS historic_fetches (
        source TEXT NOT NULL,mmsi INTEGER NOT NULL,first_day TEXT NOT NULL,
        last_day TEXT NOT NULL,received INTEGER NOT NULL,in_region INTEGER NOT NULL,
        added INTEGER NOT NULL,completed_at TEXT NOT NULL,
        PRIMARY KEY(source,mmsi,first_day,last_day))''')
    con.commit()
    return con


def fleet():
    try:
        return json.loads(FLEET_FILE.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}


def haversine(a, b):
    p1, q1 = math.radians(a[0]), math.radians(b[0])
    dp, dq = p1-q1, math.radians(a[1]-b[1])
    x = math.sin(dp/2)**2 + math.cos(p1)*math.cos(q1)*math.sin(dq/2)**2
    return 12742 * math.asin(min(1, math.sqrt(x)))


def sea_point(lat, lon):
    return 68.5 <= lat <= 71.2 and 15.5 <= lon <= 24.5


def valid_coordinates(lat, lon):
    return math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180


def in_tromso_exclusion(lat, lon):
    """Exclude Tromsøya and its harbour approaches from search evidence."""
    return ((lat - 69.665) / 0.105) ** 2 + ((lon - 18.970) / 0.205) ** 2 <= 1


def port_distance(lat, lon):
    return min(haversine((lat, lon), p) for p in PORTS)


HARBOR_INDEX = None


def near_harbor(lat, lon):
    """Known port approaches plus 700 m around mapped docking facilities."""
    global HARBOR_INDEX
    if port_distance(lat, lon) < 3.5:
        return True
    if HARBOR_INDEX is None:
        HARBOR_INDEX = {}
        try:
            for point in json.loads((DATA/'harbors.json').read_text(encoding='utf-8'))['points']:
                key = (math.floor(point['lat']/.02), math.floor(point['lon']/.06))
                HARBOR_INDEX.setdefault(key, []).append((point['lat'],point['lon']))
        except (OSError,ValueError,KeyError):
            pass
    key = (math.floor(lat/.02), math.floor(lon/.06))
    return any(haversine((lat,lon), point) <= .7
               for a in (-1,0,1) for b in (-1,0,1)
               for point in HARBOR_INDEX.get((key[0]+a,key[1]+b), []))


def timestamp(value):
    if not value:
        return None
    value = str(value).strip()
    try:
        if value.isdigit():
            dt = datetime.fromtimestamp(int(value)/1000 if len(value) > 11 else int(value), timezone.utc)
        else:
            value = re.sub(r'([T ]\d{2}:\d{2}:\d{2})\.(\d+)',
                           lambda m: m[1] + '.' + (m[2] + '000000')[:6], value)
            dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            dt = dt.astimezone(timezone.utc)
        return dt.replace(microsecond=0).isoformat().replace('+00:00', 'Z')
    except (ValueError, OverflowError):
        for pattern in ('%Y%m%d%H%M', '%d.%m.%Y %H:%M:%S', '%d/%m/%Y %H:%M:%S'):
            try:
                return datetime.strptime(value, pattern).replace(tzinfo=timezone.utc).isoformat().replace('+00:00', 'Z')
            except ValueError:
                continue
    return None


def store(rows):
    if not rows:
        return 0
    with LOCK, connect() as con:
        before = con.total_changes
        con.executemany('INSERT OR IGNORE INTO positions VALUES (?,?,?,?,?,?,?,?)', rows)
        con.commit()
        return con.total_changes - before


def excluded():
    return set(json.loads(EXCLUDED_FILE.read_text())) if EXCLUDED_FILE.exists() else set()


def candidate_score(vessel, history_count=0):
    if vessel.get('mmsi') in excluded():
        return (0, ['Excluded by user'])
    typ = vessel.get('ship_type') or 0
    name = vessel.get('name', '').upper()
    if any(word in name for word in ('FERRY', 'FERJE', 'FERGE')):
        return (0, ['Ferry name; excluded from tour inference'])
    if typ not in CANDIDATE_TYPES:
        return (0, ['AIS category not suitable for tour screening'])
    length = vessel.get('length')
    score, reasons = 20, ['Passenger or leisure AIS category']
    if length is not None and 10 <= length <= 65:
        score += 15; reasons.append('Tour-compatible vessel length')
    if (vessel.get('lat', 0) > 69.90 and vessel.get('lon', 0) > 20.35):
        score += 15; reasons.append('Operating in the Skjervøy search region')
    if (vessel.get('speed') is not None and 0.5 <= vessel['speed'] <= 7
            and not in_tromso_exclusion(vessel['lat'], vessel['lon'])
            and port_distance(vessel['lat'], vessel['lon']) > 3.5):
        score += 10; reasons.append('Low speed away from primary harbours')
    if history_count >= 12:
        score += 10; reasons.append('Repeated AIS observations collected')
    if 60 <= typ < 70 and history_count >= 4:
        score += 20; reasons.append('Passenger registration; local tour assumption, ferry status unconfirmed')
    name = vessel.get('name', '').upper()
    if any(word in name for word in ('WHALE', 'SAFARI', 'EXPLORER', 'POLAR', 'ARCTIC')):
        score += 10; reasons.append('Name contains tourism-related terms')
    return min(80, score), reasons


def parse_live_features(data, registry=None, excluded_ids=None):
    if not isinstance(data, dict) or not isinstance(data.get('features'), list):
        raise ValueError('Unexpected Kystverket AIS response')
    recent, records = [], []
    for feature in data.get('features', []):
        props = feature.get('properties') or {}
        coords = (feature.get('geometry') or {}).get('coordinates') or []
        if coords and isinstance(coords[0], list):
            coords = coords[-1]
        if len(coords) < 2:
            continue
        try:
            lon, lat = float(coords[0]), float(coords[1])
            mmsi = int(props['mmsi'])
        except (ValueError, KeyError, TypeError):
            continue
        if not valid_coordinates(lat, lon):
            continue
        try:
            ship_type = int(props.get('ship_type') or 0)
        except (TypeError,ValueError):
            ship_type = 0
        try:
            speed = float(props.get('speed'))
            if not math.isfinite(speed) or speed < 0 or speed > 60:
                speed = None
        except (ValueError, TypeError):
            speed = None
        ts = timestamp(props.get('date_time_utc'))
        if not ts:
            continue
        try:
            length = int(props.get('length'))
        except (ValueError, TypeError):
            length = None
        kind = 'vessel'
        name = str(props.get('ship_name') or mmsi)
        def angle(*names):
            for key in names:
                try:
                    value = float(props[key])
                    if math.isfinite(value) and 0 <= value < 360:
                        return value
                except (KeyError, ValueError, TypeError):
                    pass
            return None
        v = {'mmsi': mmsi, 'name': name, 'lat': lat, 'lon': lon, 'speed': speed,
             'course':angle('course', 'course_over_ground', 'cog'),
             'heading':angle('heading', 'true_heading'),
             'ts': ts, 'kind': kind, 'ship_type': ship_type, 'length': length,
             'callsign':props.get('callsign'), 'destination':props.get('destination'),
             'imo':props.get('imo'), 'navStatus':props.get('navigational_status',props.get('status')),
             'receiver':props.get('receiver'), 'updateMode':'snapshot'}
        recent.append(v)
        if sea_point(lat, lon):
            records.append((mmsi, ts, lat, lon, speed, name, kind, 'Kystverket AIS'))
    return recent, records




def barentswatch_configured():
    return bool(os.getenv('BARENTSWATCH_CLIENT_ID') and os.getenv('BARENTSWATCH_CLIENT_SECRET'))


def ais_settings_status():
    return {'mode':'barentswatch' if barentswatch_configured() else 'public'}


def save_ais_settings(config):
    global LAST_REQUEST, LAST_PAYLOAD, AIS_COOLDOWN_UNTIL
    mode = config.get('mode')
    if mode not in ('public', 'barentswatch'):
        raise ValueError('Choose a valid boat data connection')
    value = {'mode':mode}
    if mode == 'barentswatch':
        for key in ('clientId', 'clientSecret'):
            text = config.get(key)
            if not isinstance(text, str) or not text.strip() or len(text) > 2000 or any(c in text for c in '\r\n\x00'):
                raise ValueError('Enter both BarentsWatch client ID and client secret')
            value[key] = text.strip()
    with LOCK:
        changed = (mode != ais_settings_status()['mode'] or
                   (mode == 'barentswatch' and
                    (value['clientId'] != os.getenv('BARENTSWATCH_CLIENT_ID') or
                     value['clientSecret'] != os.getenv('BARENTSWATCH_CLIENT_SECRET'))))
        write_json_atomic(DATA/'ais_settings.json', value)
        with AIS_TOKEN_LOCK:
            apply_ais_settings(value)
            if changed:
                if LIVE_STREAM is not None:
                    LIVE_STREAM.stop()
                BARENTSWATCH_TOKEN.update(value=None, expires=0.0)
                LAST_REQUEST, LAST_PAYLOAD, AIS_COOLDOWN_UNTIL = 0.0, None, 0.0
        return ais_settings_status()


def barentswatch_token():
    with AIS_TOKEN_LOCK:
        return _barentswatch_token()


def invalidate_ais_token():
    with AIS_TOKEN_LOCK:
        BARENTSWATCH_TOKEN.update(value=None, expires=0.0)


def _barentswatch_token():
    if BARENTSWATCH_TOKEN['value'] and time.monotonic() < BARENTSWATCH_TOKEN['expires']:
        return BARENTSWATCH_TOKEN['value']
    body = urlencode({
        'client_id': os.environ['BARENTSWATCH_CLIENT_ID'],
        'client_secret': os.environ['BARENTSWATCH_CLIENT_SECRET'],
        'scope': 'ais',
        'grant_type': 'client_credentials',
    }).encode('utf-8')
    request = urllib.request.Request(
        BARENTSWATCH_TOKEN_URL, data=body, method='POST',
        headers={'Content-Type': 'application/x-www-form-urlencoded',
                 'User-Agent': 'WhaleSpotter/2.1'})
    with urllib.request.urlopen(request, timeout=20) as response:
        result = json.load(response)
    token = result.get('access_token')
    if not token:
        raise ValueError('BarentsWatch did not return an access token')
    ttl = max(30, int(result.get('expires_in', 3600)) - 60)
    BARENTSWATCH_TOKEN.update(value=token, expires=time.monotonic() + ttl)
    return token


def parse_barentswatch_positions(data, registry=None, excluded_ids=None):
    if not isinstance(data, list):
        raise ValueError('Unexpected BarentsWatch AIS response')
    features = []
    for record in data:
        try:
            lat, lon = float(record['latitude']), float(record['longitude'])
        except (KeyError, ValueError, TypeError):
            continue
        if not valid_coordinates(lat, lon):
            continue
        features.append({
            'geometry': {'coordinates': [lon, lat]},
            'properties': {
                'mmsi': record.get('mmsi'),
                'ship_name': record.get('name'),
                'ship_type': record.get('shipType'),
                'length': record.get('shipLength'),
                'callsign': record.get('callSign'),
                'destination': record.get('destination'),
                'imo': record.get('imoNumber'),
                'navigational_status': record.get('navigationalStatus'),
                'receiver': record.get('stream'),
                'speed': record.get('speedOverGround'),
                'course': record.get('courseOverGround'),
                'heading': record.get('trueHeading'),
                'date_time_utc': record.get('msgtime'),
            },
        })
    return parse_live_features(
        {'features': features}, registry=registry, excluded_ids=excluded_ids)


def ais_filter(stream=False, nationwide=True):
    result = {'modelType':'Simple' if stream else 'Full', 'modelFormat':'Json'}
    if stream or not nationwide:
        b = STREAM_BOUNDS
        result['geometry'] = {'type':'Polygon', 'coordinates':[
            [[b['west'],b['south']],[b['east'],b['south']],[b['east'],b['north']],
             [b['west'],b['north']],[b['west'],b['south']]]]}
    if stream:
        result['downsample'] = False
    return result


def open_barentswatch_stream():
    request = urllib.request.Request(BARENTSWATCH_STREAM_URL,
        data=json.dumps(ais_filter(stream=True)).encode(), headers={
            'Content-Type':'application/json', 'Accept-Encoding':'gzip', 'User-Agent':'WhaleSpotter/0.8.5'})
    request.add_unredirected_header('Authorization', 'Bearer ' + barentswatch_token())
    from ais_stream import StreamResponse
    return StreamResponse(urllib.request.urlopen(request, timeout=20))


def get_live_stream():
    global LIVE_STREAM
    with AIS_SERVICE_LOCK:
        if LIVE_STREAM is None:
            from ais_stream import LiveAIS
            LIVE_STREAM = LiveAIS(sys.modules[__name__])
        return LIVE_STREAM


def persist_stream_positions(vessels):
    global STREAM_MAINTENANCE_AT
    # Only received AIS reports enter history; local display refreshes add nothing.
    with LOCK:
        rows, times = [], dict(STREAM_HISTORY_TIMES)
        for v in vessels:
            if not sea_point(v['lat'], v['lon']):
                continue
            seconds = datetime.fromisoformat(v['ts'].replace('Z','+00:00')).timestamp()
            if seconds-times.get(v['mmsi'],0) < 30:
                continue
            rows.append((v['mmsi'],v['ts'],v['lat'],v['lon'],v['speed'],v['name'],'vessel',v['source']))
            times[v['mmsi']] = seconds
        added = store(rows)
        STREAM_HISTORY_TIMES.update(times)
    cache_live_positions(vessels, 'BarentsWatch AIS', datetime.now(timezone.utc))
    with connect() as con:
        con.executemany('''INSERT INTO vessel_meta VALUES(?,?,?,?,?) ON CONFLICT(mmsi)
            DO UPDATE SET ship_type=excluded.ship_type, length=excluded.length,
            name=excluded.name, seen=excluded.seen WHERE excluded.seen >= vessel_meta.seen''',
            [(v['mmsi'],v.get('ship_type',0),v.get('length'),v['name'],v['ts']) for v in vessels])
    if time.monotonic()-STREAM_MAINTENANCE_AT >= 120:
        STREAM_MAINTENANCE_AT = time.monotonic()
        schedule_live_maintenance(datetime.now(timezone.utc), 'BarentsWatch AIS')
    return added


def live_view(cursor=None, online=True):
    global INTERNET_AVAILABLE
    INTERNET_AVAILABLE = online
    if not online:
        if LIVE_STREAM is not None:
            LIVE_STREAM.stop()
            result = LIVE_STREAM.view(cursor)
        else:
            result = saved_live() or {'vessels':[], 'offline':True,
                                     'coverage':live_coverage(scope=None, interval_seconds=None)}
        return dict(result, offline=True, refreshAfterMs=5000, stream={'state':'offline','connected':False})
    if barentswatch_configured():
        service = get_live_stream()
        service.touch()
        return service.view(cursor)
    result = load_live()
    return dict(result, refreshAfterMs=120000, stream={'state':'public','connected':False})


def fetch_barentswatch(nationwide=True):
    token = barentswatch_token()
    request = urllib.request.Request(
        BARENTSWATCH_LIVE_URL, data=json.dumps(ais_filter(nationwide=nationwide)).encode(),
        headers={'Content-Type':'application/json', 'Accept': 'application/json',
                 'Accept-Encoding':'gzip', 'User-Agent': 'WhaleSpotter/0.8.5'})
    request.add_unredirected_header('Authorization', 'Bearer ' + token)
    try:
        with urllib.request.urlopen(request, timeout=12) as response:
            raw=response.read()
            if getattr(response,'headers',{}).get('Content-Encoding') == 'gzip':raw=gzip.decompress(raw)
            return json.loads(raw)
    except urllib.error.HTTPError as exc:
        if exc.code != 401:
            raise
        invalidate_ais_token()
        request.add_unredirected_header('Authorization', 'Bearer ' + barentswatch_token())
        with urllib.request.urlopen(request, timeout=12) as response:
            raw=response.read()
            if getattr(response,'headers',{}).get('Content-Encoding') == 'gzip':raw=gzip.decompress(raw)
            return json.loads(raw)


def fetch_kystverket():
    since = datetime.now(timezone.utc) - timedelta(minutes=20)
    url = LIVE_URL + '?' + urlencode({'timeStamp': timestamp(since.isoformat())})
    request = urllib.request.Request(
        url, headers={'User-Agent': 'WhaleSpotter/0.8.3',
                      'Accept': 'application/json', 'Accept-Encoding': 'gzip'})
    with urllib.request.urlopen(request, timeout=35) as response:
        raw = response.read()
        if response.headers.get('Content-Encoding') == 'gzip':
            raw = gzip.decompress(raw)
        return json.loads(raw)


def load_live():
    global LAST_REQUEST, LAST_PAYLOAD, AIS_COOLDOWN_UNTIL
    if LIVE_STREAM is not None and LIVE_STREAM.healthy():
        return LIVE_STREAM.view()
    with AIS_FETCH_LOCK:
        if time.monotonic()<AIS_COOLDOWN_UNTIL:
            saved = saved_live()
            if saved:
                return saved
            raise RuntimeError('AIS provider requested a temporary pause')
        if LAST_PAYLOAD is not None and time.monotonic() - LAST_REQUEST < 75:
            return dict(LAST_PAYLOAD, cached=True)
        FEED_STATUS['last_attempt'] = datetime.now(timezone.utc).isoformat()
        try:
            fallback_error = None
            source = 'Kystverket AIS'
            if barentswatch_configured():
                try:
                    data = fetch_barentswatch(nationwide=False)
                    recent, records = parse_barentswatch_positions(data)
                    if not recent:
                        raise ValueError('No usable AIS positions in provider response')
                    source = 'BarentsWatch AIS'
                except (OSError, ValueError, KeyError, urllib.error.URLError) as exc:
                    fallback_error = type(exc).__name__ + ': ' + str(exc)
                    data = fetch_kystverket()
                    recent, records = parse_live_features(data)
            else:
                data = fetch_kystverket()
                recent, records = parse_live_features(data)
            if not recent:
                raise ValueError('AIS feed returned no valid positions')
            source_rows = [row[:-1] + (source,) for row in records]
            added = store(source_rows)
            with connect() as con:
                con.executemany('''INSERT INTO vessel_meta VALUES(?,?,?,?,?) ON CONFLICT(mmsi)
                    DO UPDATE SET ship_type=excluded.ship_type, length=excluded.length,
                    name=excluded.name, seen=excluded.seen''',
                    [(v['mmsi'],v['ship_type'],v['length'],v['name'],v['ts']) for v in recent])
            captured = datetime.now(timezone.utc)
            cache_live_positions(recent, source, captured)
            vessels = recent_live_positions(captured)
            LAST_REQUEST = time.monotonic()
            LAST_PAYLOAD = {'vessels': vessels, 'captured': captured.isoformat(), 'added': added,
                            'source': source, 'fallbackError': fallback_error,
                            'cached': False, 'total': len(vessels),
                            'coverage':live_coverage(snapshot_at=captured.isoformat(),
                                interval_seconds=LIVE_POLL_SECONDS,
                                scope='northern-study-area' if source=='BarentsWatch AIS' else 'norway-open-ais')}
            FEED_STATUS.update({'last_success': captured.isoformat(), 'error': None,
                                'records': len(recent), 'source': source,
                                'fallback_error': fallback_error})
            schedule_live_maintenance(captured, source)
            return LAST_PAYLOAD
        except Exception as exc:
            AIS_COOLDOWN_UNTIL = time.monotonic()+150
            if isinstance(exc,urllib.error.HTTPError) and exc.code==429:
                AIS_COOLDOWN_UNTIL=time.monotonic()+retry_after_seconds(
                    exc.headers.get('Retry-After'))
            FEED_STATUS['error'] = str(exc)
            raise


def schedule_live_maintenance(captured, source):
    if not _LIVE_MAINTENANCE_LOCK.acquire(blocking=False):return
    def work():
        try:
            FORECAST_READY.wait(timeout=120)
            time.sleep(2)
            store_priority_snapshot(captured, source)
            label_finished_forecasts()
        except (OSError,sqlite3.Error,ValueError) as exc:print('[AIS MAINTENANCE]',type(exc).__name__)
        finally:_LIVE_MAINTENANCE_LOCK.release()
    threading.Thread(target=work,daemon=True,name='ais-maintenance').start()


def cache_live_positions(vessels, source, now):
    """Persist actual reports, never advance a timestamp because a poll succeeded."""
    cutoff = timestamp((now - LIVE_POSITION_TTL).isoformat())
    future = timestamp((now + timedelta(minutes=5)).isoformat())
    records = []
    for v in vessels:
        ts = timestamp(v.get('ts'))
        if ts and cutoff <= ts <= future and valid_coordinates(v['lat'], v['lon']):
            value = dict(v, ts=ts, source=source, updateMode=v.get('updateMode','snapshot'))
            records.append((v['mmsi'], ts, json.dumps(value, allow_nan=False)))
    with connect() as con:
        con.executemany('''INSERT INTO live_vessels VALUES(?,?,?) ON CONFLICT(mmsi)
            DO UPDATE SET ts=excluded.ts, payload=excluded.payload
            WHERE excluded.ts >= live_vessels.ts''', records)
        con.execute('DELETE FROM live_vessels WHERE ts < ? OR ts > ?', (cutoff, future))


def recent_live_positions(now=None):
    now = now or datetime.now(timezone.utc)
    cutoff = timestamp((now - LIVE_POSITION_TTL).isoformat())
    future = timestamp((now + timedelta(minutes=5)).isoformat())
    with connect() as con:
        if not con.execute("SELECT 1 FROM maintenance_state WHERE task='live_cache_initialized'").fetchone():
            rows = con.execute('''SELECT mmsi,ts,lat,lon,speed,vessel,kind,source FROM positions
                WHERE ts >= ? AND ts <= ? AND source IN ('Kystverket AIS','BarentsWatch AIS')
                ORDER BY ts''', (cutoff, future)).fetchall()
            for r in rows:
                if not valid_coordinates(r[2], r[3]):
                    continue
                value = {'mmsi':r[0], 'ts':r[1], 'lat':r[2], 'lon':r[3], 'speed':r[4],
                         'name':r[5], 'kind':r[6], 'source':r[7], 'updateMode':'snapshot'}
                con.execute('''INSERT INTO live_vessels VALUES(?,?,?) ON CONFLICT(mmsi)
                    DO UPDATE SET ts=excluded.ts, payload=excluded.payload
                    WHERE excluded.ts > live_vessels.ts''', (r[0], r[1], json.dumps(value)))
            con.execute('INSERT OR IGNORE INTO maintenance_state VALUES(?,?)',
                        ('live_cache_initialized', timestamp(now.isoformat())))
        rows = con.execute('SELECT payload FROM live_vessels WHERE ts >= ? AND ts <= ? ORDER BY ts DESC',
                           (cutoff, future)).fetchall()
    vessels = []
    for row in rows:
        v = json.loads(row[0])
        v.setdefault('updateMode', 'snapshot')
        when = datetime.fromisoformat(v['ts'].replace('Z', '+00:00'))
        v['ageMinutes'] = max(0, round((now - when).total_seconds()/60))
        vessels.append(v)
    return vessels


def saved_live():
    vessels = recent_live_positions()
    if not vessels:
        return None
    return {'vessels':vessels, 'captured':FEED_STATUS['last_success'], 'added':0,
            'source':'Saved AIS', 'cached':True, 'offline':True, 'total':len(vessels),
            'coverage':live_coverage(scope=None, interval_seconds=None)}


def ocean_forecast(area, point=None):
    """Fetch a MET Norway model point, honoring provider cache headers."""
    if point is None and area not in OCEAN_POINTS:
        raise ValueError('Unknown ocean area')
    lat, lon = point if point is not None else OCEAN_POINTS[area]
    path = OCEAN_CACHE / f'{area}.json'
    now = datetime.now(timezone.utc)
    with OCEAN_LOCK:
        cached = None
        if path.exists():
            try:
                cached = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                pass
        if time.time()<OCEAN_COOLDOWN.get(area,0):
            if cached:
                return ocean_summary(area,cached,True,point)
            raise RuntimeError('Ocean provider requested a temporary pause')
        try:
            expiry = parsedate_to_datetime(cached['expires']) if cached else None
            if expiry and expiry > now:
                return ocean_summary(area, cached, False, point)
        except (KeyError, TypeError, ValueError):
            pass
        headers = {
            'User-Agent': 'WhaleSpotter/3.0 (+https://github.com/CarlAlbertCode/WhaleSpotter)',
            'Accept': 'application/json', 'Accept-Encoding': 'gzip',
        }
        if cached and cached.get('lastModified'):
            headers['If-Modified-Since'] = cached['lastModified']
        url = 'https://api.met.no/weatherapi/oceanforecast/2.0/complete?' + urlencode({
            'lat': f'{lat:.4f}', 'lon': f'{lon:.4f}'})
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=15) as response:
                raw = response.read(4 * 1024 * 1024)
                if response.headers.get('Content-Encoding') == 'gzip':
                    raw = gzip.decompress(raw)
                model = json.loads(raw)
                next_expiry = response.headers.get('Expires')
                modified = response.headers.get('Last-Modified')
            cached = {'model': model, 'expires': next_expiry,
                      'lastModified': modified, 'fetchedAt': now.isoformat()}
            tmp = path.with_suffix('.tmp')
            tmp.write_text(json.dumps(cached, ensure_ascii=False), encoding='utf-8')
            tmp.replace(path)
            return ocean_summary(area, cached, False, point)
        except urllib.error.HTTPError as exc:
            if exc.code == 304 and cached:
                cached['expires'] = exc.headers.get('Expires') or (now + timedelta(minutes=30)).isoformat()
                path.write_text(json.dumps(cached, ensure_ascii=False), encoding='utf-8')
                return ocean_summary(area, cached, False, point)
            if exc.code in (429,503):
                OCEAN_COOLDOWN[area] = time.time()+retry_after_seconds(
                    exc.headers.get('Retry-After'))
            if cached:
                return ocean_summary(area, cached, True, point)
            raise
        except (OSError, ValueError, urllib.error.URLError):
            if cached:
                return ocean_summary(area, cached, True, point)
            raise


def ocean_summary(area, cache, stale, point=None):
    model = cache['model']
    coords = model['geometry']['coordinates']
    lat, lon = point if point is not None else OCEAN_POINTS[area]
    rows = []
    for item in model['properties']['timeseries']:
        values = item.get('data', {}).get('instant', {}).get('details', {})
        if not values:
            continue
        rows.append({'time': item['time'],
                     'waveHeightM': values.get('sea_surface_wave_height'),
                     'waveDirectionDeg': values.get('sea_surface_wave_from_direction'),
                     'currentSpeedMs': values.get('sea_water_speed'),
                     'currentDirectionDeg': values.get('sea_water_to_direction'),
                     'waterTempC': values.get('sea_water_temperature')})
    return {'area': area, 'source': 'MET Norway Oceanforecast 2.0',
            'requested': {'lat': lat, 'lon': lon},
            'modelPoint': {'lat': coords[1], 'lon': coords[0]},
            'modelDistanceKm': round(haversine((lat, lon), (coords[1], coords[0])), 1),
            'updatedAt': model['properties']['meta']['updated_at'],
            'fetchedAt': cache['fetchedAt'], 'stale': stale, 'hours': rows}


def recent_tour_context(place, now=None):
    """Use the prior two weeks as dated context, never as a current sighting."""
    now = now or datetime.now(timezone.utc)
    since = (now-timedelta(days=14)).isoformat().replace('+00:00','Z')
    lat_range = 12/111.2
    lon_range = 12/(111.2*math.cos(math.radians(place[0])))
    with connect() as con:
        rows = con.execute('''SELECT mmsi,ts,lat,lon,speed,vessel FROM positions
            WHERE ts>=? AND ts<=?
            AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ? ORDER BY mmsi,ts''',
            (since,now.isoformat().replace('+00:00','Z'),
             place[0]-lat_range,place[0]+lat_range,
             place[1]-lon_range,place[1]+lon_range)).fetchall()
    registry = None
    events = events_from_points(rows,registry)
    encounters = {}
    for event in events:
        if not event['encounterProxy'] or haversine(place,(event['lat'],event['lon']))>8:
            continue
        when = datetime.fromisoformat(event['day']+'T'+event['time']+':00+00:00')
        if 0 <= (now-when).total_seconds() <= 14*86400:
            key = (event['mmsi'],event['day'])
            encounters[key] = max(when,encounters.get(key,when))
    visits = {}
    for mmsi,ts,lat,lon,speed,vessel in rows:
        if (haversine(place,(lat,lon))>8 or near_harbor(lat,lon)
                or speed is None or speed>7):
            continue
        key = (mmsi,ts[:10])
        first,last,count = visits.get(key,(ts,ts,0))
        visits[key] = (min(first,ts),max(last,ts),count+1)
    searched = sum(count>=4 and
                   (datetime.fromisoformat(last.replace('Z','+00:00'))-
                    datetime.fromisoformat(first.replace('Z','+00:00'))).total_seconds()>=600
                   for first,last,count in visits.values())
    ages = [(now-when).total_seconds()/3600 for when in encounters.values()]
    return {'tour_encounter_proxies_24h':min(10,sum(age<=24 for age in ages)),
            'tour_encounter_proxies_7d':min(20,sum(age<=7*24 for age in ages)),
            'tour_encounter_proxies_14d':min(30,len(ages)),
            'tour_search_days_14d':min(30,searched),
            'hours_since_tour_encounter':round(min(336,min(ages,default=336)),1)}


def capture_forecast_sample(area, ocean):
    """Freeze inputs before a future tour encounter can be observed."""
    if ocean['stale'] or ocean['modelDistanceKm'] > 10:
        return False
    now = datetime.now(timezone.utc)
    with connect() as con:
        last = con.execute('SELECT MAX(issued_at) FROM forecast_samples WHERE area=?', (area,)).fetchone()[0]
        if last and (now-datetime.fromisoformat(last.replace('Z','+00:00'))).total_seconds()<6*3600:
            return False
    row = min(ocean['hours'], key=lambda item: abs(
        (datetime.fromisoformat(item['time'].replace('Z','+00:00'))-now).total_seconds()))
    if any(row.get(key) is None for key in ('waveHeightM','currentSpeedMs',
                                            'currentDirectionDeg','waterTempC')):
        return False
    place = OCEAN_POINTS[area]
    tour_context = recent_tour_context(place,now)
    since = (now-timedelta(hours=6)).isoformat().replace('+00:00','Z')
    with connect() as con:
        fishing = con.execute('''SELECT mmsi,lat,lon FROM positions
            WHERE kind='fishing' AND speed BETWEEN 0.5 AND 5 AND ts>=?''',(since,)).fetchall()
    fishing_count = len({mmsi for mmsi,lat,lon in fishing
                         if haversine(place,(lat,lon))<=8 and not near_harbor(lat,lon)
                         and not in_tromso_exclusion(lat,lon)})
    def reports(items):
        total = 0
        for item in items:
            try:
                age = (now-datetime.fromisoformat(item['time'].replace('Z','+00:00'))).total_seconds()
                if 0<=age<=24*3600 and haversine(place,(item['lat'],item['lon']))<=8:
                    total += 1
            except (KeyError,TypeError,ValueError):
                continue
        return min(10,total)
    direction = math.radians(row['currentDirectionDeg'])
    day = now.timetuple().tm_yday
    hour = now.hour+now.minute/60
    features = {
        'behavior_only':1, 'latitude':place[0], 'longitude':place[1],
        'season_sin':math.sin(2*math.pi*day/365.25),
        'season_cos':math.cos(2*math.pi*day/365.25),
        'hour_sin':math.sin(2*math.pi*hour/24),
        'hour_cos':math.cos(2*math.pi*hour/24),
        'wave_height_m':row['waveHeightM'],
        'current_speed_ms':row['currentSpeedMs'],
        'current_east_ms':row['currentSpeedMs']*math.sin(direction),
        'current_north_ms':row['currentSpeedMs']*math.cos(direction),
        'water_temp_c':row['waterTempC'],
        'model_distance_km':ocean['modelDistanceKm'],
        'fishing_boats_6h':0,
        **tour_context,
        'whale_reports_24h':reports(read_sightings()),
        'herring_reports_24h':0}
    with connect() as con:
        con.execute('''INSERT OR IGNORE INTO forecast_samples
            (issued_at,area,horizon_hours,features_json) VALUES(?,?,?,?)''',
            (now.isoformat().replace('+00:00','Z'),area,6,json.dumps(features)))
    return True


def label_finished_forecasts():
    """A missed tour encounter is not a verified whale absence."""
    now = datetime.now(timezone.utc)
    with connect() as con:
        pending = con.execute('''SELECT issued_at,area,horizon_hours
            FROM forecast_samples WHERE target IS NULL''').fetchall()
    labeled = 0
    registry = None
    for issued,area,horizon in pending:
        start = datetime.fromisoformat(issued.replace('Z','+00:00'))
        end = start+timedelta(hours=horizon)
        if end>now:
            continue
        with connect() as con:
            rows = con.execute('''SELECT mmsi,ts,lat,lon,speed,vessel FROM positions
                WHERE ts>? AND ts<=? ORDER BY ts''',
                (issued,end.isoformat().replace('+00:00','Z'))).fetchall()
        if area not in OCEAN_POINTS:
            with connect() as con:
                con.execute('''UPDATE forecast_samples SET target=-1,label_source=?
                    WHERE issued_at=? AND area=?''',
                    ('excluded search area', issued, area))
            labeled += 1
            continue
        place = OCEAN_POINTS[area]
        visits = {}
        for row in rows:
            if haversine(place,(row[2],row[3]))<=8:
                visits.setdefault(row[0],[]).append(row)
        effort = any(len(series)>=4 and
                     (datetime.fromisoformat(series[-1][1].replace('Z','+00:00'))-
                      datetime.fromisoformat(series[0][1].replace('Z','+00:00'))).total_seconds()>=600
                     for series in visits.values())
        events = events_from_points(rows, registry)
        encounter = any(event['encounterProxy'] and
                        haversine(place,(event['lat'],event['lon']))<=8 for event in events)
        target = 1 if encounter else (0 if effort else -1)
        source = ('future vessel stop/circle' if encounter else
                  'vessel visit without stop/circle' if effort else
                  'no vessel search effort')
        with connect() as con:
            con.execute('''UPDATE forecast_samples SET target=?,label_source=?
                WHERE issued_at=? AND area=?''',(target,source,issued,area))
        labeled += 1
    return labeled


def model_readiness():
    with connect() as con:
        rows = con.execute("SELECT issued_at,area,features_json,target FROM forecast_samples WHERE area!='tromso'").fetchall()
    rows = [r for r in rows if json.loads(r[2]).get('behavior_only')==1]
    status = predictive_model.readiness(rows)
    report = DATA / 'historic_model_report.json'
    if report.exists():
        try:
            status['historic'] = json.loads(report.read_text(encoding='utf-8'))
        except (OSError,ValueError):
            pass
    return status


def retrain_encounter_model():
    with connect() as con:
        rows = con.execute("SELECT issued_at,area,features_json,target FROM forecast_samples WHERE area!='tromso'").fetchall()
    rows = [r for r in rows if json.loads(r[2]).get('behavior_only')==1]
    status = predictive_model.readiness(rows, include_model=True)
    model = status.pop('model', None)
    if model:
        artifact = {'behaviorOnly':True,'trainedAt':datetime.now(timezone.utc).isoformat(),
                    'trainedThrough':max(row[0] for row in rows if row[3] in (0,1)),
                    'target':status['target'],'status':status,'model':model}
        temp = ENCOUNTER_MODEL_FILE.with_suffix('.tmp')
        temp.write_text(json.dumps(artifact,ensure_ascii=False),encoding='utf-8')
        temp.replace(ENCOUNTER_MODEL_FILE)
    elif ENCOUNTER_MODEL_FILE.exists():
        ENCOUNTER_MODEL_FILE.unlink()
    return status


def encounter_forecast(area):
    if area not in OCEAN_POINTS:
        raise ValueError('Unknown ocean area')
    if not ENCOUNTER_MODEL_FILE.exists():
        return {'available':False,'reason':'Model has not passed later-time and held-out-area tests.'}
    artifact = json.loads(ENCOUNTER_MODEL_FILE.read_text(encoding='utf-8'))
    if not artifact.get('behaviorOnly'):
        return {'available':False,'reason':'Waiting for behavior-only training outcomes.'}
    with connect() as con:
        sample = con.execute('''SELECT issued_at,features_json FROM forecast_samples
            WHERE area=? ORDER BY issued_at DESC LIMIT 1''',(area,)).fetchone()
    if not sample or (datetime.now(timezone.utc)-datetime.fromisoformat(
            sample[0].replace('Z','+00:00'))).total_seconds()>6*3600:
        return {'available':False,'reason':'No recent input snapshot for this area.'}
    return {'available':True,'area':area,'issuedAt':sample[0],
            'horizonHours':6,'target':artifact['target'],
            'chance':round(predictive_model.predict(artifact['model'],json.loads(sample[1])),3),
            'notWhalePresence':True,'trainedAt':artifact['trainedAt']}


def normalize(row, registry=None):
    d = {str(k).strip().lower().replace(' ', '_'): v for k,v in row.items() if k}
    def pick(*names):
        for name in names:
            if name in d and d[name] not in ('', None):
                return d[name]
        return None
    try:
        mmsi = int(float(pick('mmsi', 'mmsi_id', 'mmsiid', 'mmsiids')))
        lat = float(pick('latitude', 'lat', 'y', 'breddegrad'))
        lon = float(pick('longitude', 'lon', 'lng', 'long', 'x', 'lengdegrad'))
        if not sea_point(lat, lon):
            return None
    except (TypeError, ValueError, OverflowError):
        return None
    ts = timestamp(pick('date_time_utc', 'timestamp', 'time', 'datetime', 'date', 'position_time', 'msgtime', 'ais_timestamp', 'date_time'))
    if not ts:
        return None
    try:
        speed = pick('sog', 'speed', 'speed_over_ground', 'speed_knots', 'knots', 'fart')
        speed = float(speed) if speed is not None else None
        if speed is not None and not (0 <= speed <= 60):
            speed = None
    except (TypeError, ValueError):
        speed = None
    reg = fleet() if registry is None else registry
    known = str(mmsi) in reg
    kind = 'vessel'
    name = reg[str(mmsi)]['name'] if known else str(pick('ship_name', 'vessel', 'name') or mmsi)[:120]
    return (mmsi, ts, lat, lon, speed, name, kind, 'Imported AIS')


IMPORT_LIMIT = 100 * 1024 * 1024
IMPORT_ROW_LIMIT = 500_000


def read_import_file(handle, limit):
    blob = handle.read(limit + 1)
    if len(blob) > limit:
        raise ValueError('Expanded file limit is 100 MB. Import a smaller AIS time window.')
    return blob


def import_files(body, filename):
    suffix = filename.lower()
    if suffix.endswith('.gz'):
        with gzip.GzipFile(fileobj=io.BytesIO(body)) as source:
            body = read_import_file(source, IMPORT_LIMIT)
        suffix = suffix[:-3]
    if not suffix.endswith('.zip'):
        yield suffix, body
        return

    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        files = [item for item in archive.infolist() if not item.is_dir()
                 and not item.filename.startswith('__MACOSX')
                 and item.filename.lower().endswith(('.csv', '.csv.gz'))]
        if not files:
            raise ValueError('ZIP has no CSV or CSV.GZ files. Select CSV in HAIS.')
        if any(item.flag_bits & 1 for item in files):
            raise ValueError('Choose a ZIP file without a password.')
        if len(files) > 100 or sum(item.file_size for item in files) > IMPORT_LIMIT:
            raise ValueError('ZIP is too large. Import a smaller AIS time window.')
        remaining = IMPORT_LIMIT
        for item in files:
            with archive.open(item) as handle:
                if item.filename.lower().endswith('.gz'):
                    with gzip.GzipFile(fileobj=handle) as source:
                        content = read_import_file(source, remaining)
                else:
                    content = read_import_file(handle, remaining)
            remaining -= len(content)
            yield '.csv', content


def import_rows(body, filename):
    if filename.endswith(('.json', '.geojson')):
        data = json.loads(body.decode('utf-8-sig'))
        if isinstance(data, dict) and isinstance(data.get('data'), list):
            for position in data['data']:
                if isinstance(position, list) and len(position) > 5:
                    yield dict(mmsi=position[0], date_time_utc=position[1], longitude=position[2],
                               latitude=position[3], sog=position[5])
        elif isinstance(data, dict) and isinstance(data.get('features'), list):
            for feature in data['features']:
                if not isinstance(feature, dict):
                    continue
                props, geometry = feature.get('properties') or {}, feature.get('geometry') or {}
                if not isinstance(props, dict) or not isinstance(geometry, dict):
                    continue
                coords = geometry.get('coordinates')
                if isinstance(coords, list) and coords and isinstance(coords[0], list):
                    coords = coords[-1]
                if isinstance(coords, list) and len(coords) >= 2:
                    yield dict(props, longitude=coords[0], latitude=coords[1])
        else:
            yield from data if isinstance(data, list) else [data]
        return

    text = body.decode('utf-8-sig', errors='replace')
    try:
        dialect = csv.Sniffer().sniff(text[:8192], delimiters=',;\t')
    except csv.Error:
        dialect = csv.excel
    yield from csv.DictReader(io.StringIO(text), dialect=dialect)


def import_ais(body, filename):
    if len(body) > IMPORT_LIMIT:
        raise ValueError('File limit is 100 MB. Import a smaller AIS time window.')
    registry = fleet()
    count, files, rows = 0, 0, []
    for suffix, content in import_files(body, filename):
        files += 1
        for item in import_rows(content, suffix):
            count += 1
            if count > IMPORT_ROW_LIMIT:
                raise ValueError('Too many AIS positions. Import a smaller AIS time window.')
            if isinstance(item, dict):
                record = normalize(item, registry)
                if record:
                    rows.append(record)
    if not rows:
        raise ValueError('No valid AIS positions. Need MMSI, UTC timestamp, latitude, longitude and speed in knots.')
    return {'added':store(rows), 'parsed':count, 'valid':len(rows), 'files':files}


def events_from_points(points, registry):
    candidates = []
    vessels = {}
    for mmsi, ts, lat, lon, speed, vessel in points:
        if (registry is not None and str(mmsi) not in registry) or speed is None or not (0 <= speed <= 40):
            continue
        vessels.setdefault((mmsi, ts[:10]), []).append({'t': datetime.fromisoformat(ts.replace('Z','+00:00')),
                                                           'lat':lat, 'lon':lon, 'speed':speed,'name':vessel,'mmsi':mmsi})
    for (_, _day), series in vessels.items():
        series.sort(key=lambda x:x['t'])
        mins = {}
        for p in series:
            k = int(p['t'].timestamp() // 60)
            if k not in mins: mins[k] = p
        simplified = list(mins.values())
        times = [point['t'] for point in simplified]
        run = []
        def finalize():
            if len(run)<4:
                return
            duration = (run[-1]['t']-run[0]['t']).total_seconds()/60
            if duration<4:
                return
            lat=sum(x['lat'] for x in run)/len(run)
            lon=sum(x['lon'] for x in run)/len(run)
            radius=max(haversine((lat,lon),(x['lat'],x['lon'])) for x in run)
            if radius>2.0 or in_tromso_exclusion(lat,lon) or near_harbor(lat,lon):
                return
            path_km=sum(haversine((a['lat'],a['lon']),(b['lat'],b['lon']))
                        for a,b in zip(run,run[1:]))
            net_km=haversine((run[0]['lat'],run[0]['lon']),
                             (run[-1]['lat'],run[-1]['lon']))
            mean_speed=sum(x['speed'] for x in run)/len(run)
            if duration >= 60 and radius < .12 and mean_speed < .5:
                return
            encounter_proxy=(duration>=8 and radius<=1.5 and
                             (mean_speed<=2 or
                              (mean_speed<=6 and path_km>=0.5 and
                               net_km<=0.65*path_km)))
            before = simplified[bisect.bisect_right(times,run[0]['t']-timedelta(minutes=40)):
                                bisect.bisect_left(times,run[0]['t'])]
            after = simplified[bisect.bisect_right(times,run[-1]['t']):
                               bisect.bisect_left(times,run[-1]['t']+timedelta(minutes=40))]
            transit = any(p['speed']>=9 for p in before+after)
            candidates.append({'vessel':run[0]['name'],'mmsi':run[0]['mmsi'], 'day':_day,
                 'time':run[0]['t'].strftime('%H:%M'), 'lat':round(lat,5),'lon':round(lon,5),
                 'minutes':round(duration), 'speed':round(mean_speed,1),
                 'radiusKm':round(radius,2),'transit':transit,
                 'pathKm':round(path_km,2),'netKm':round(net_km,2),
                 'encounterProxy':encounter_proxy})
        for p in simplified:
            if p['speed']<=7 and (not run or (p['t']-run[-1]['t']).total_seconds()<=180):
                run.append(p)
            else:
                finalize()
                run = [p] if p['speed']<=7 else []
        finalize()
    return candidates


def cluster_events(events):
    output = []
    for e in sorted(events, key=lambda x:(x['day'], x['lat'], x['lon'])):
        choice = None
        for z in output:
            if abs((datetime.fromisoformat(e['day'])-datetime.fromisoformat(z['anchor_day'])).days)<=2 and haversine((e['lat'], e['lon']),(z['lat'],z['lon']))<=3.4:
                choice = z
                break
        if choice is None:
            choice = {'lat':e['lat'],'lon':e['lon'],'anchor_day':e['day'],'events':[]}
            output.append(choice)
        choice['events'].append(e)
        n = len(choice['events'])
        choice['lat'] = round(sum(v['lat'] for v in choice['events'])/n, 5)
        choice['lon'] = round(sum(v['lon'] for v in choice['events'])/n, 5)
    for z in output:
        ids = {e['mmsi'] for e in z['events']}
        d = {e['day'] for e in z['events']}
        max_duration = max(e['minutes'] for e in z['events'])
        max_day = max(d)
        multi_same_day = any(
            a['mmsi'] != b['mmsi'] and a['day'] == b['day']
            and abs((datetime.fromisoformat(a['day'] + 'T' + a['time']) -
                     datetime.fromisoformat(b['day'] + 'T' + b['time'])).total_seconds()) <= 5400
            and haversine((a['lat'], a['lon']), (b['lat'], b['lon'])) <= 3.5
            for a in z['events'] for b in z['events']
        )
        score = min(85, 20+min(28,max_duration*0.6)+min(18,len(z['events'])*4)+(24 if multi_same_day else 0))
        if len(ids)==1: score=min(score,59)
        level='high' if round(score)>=70 and multi_same_day else ('medium' if score>=42 else 'low')
        fishing_nearby = len({mmsi for e in z['events'] for mmsi in e.get('fishingNearbyIds', [])})
        z.update({'level':level,'score':round(score), 'vessels':len(ids),'days':len(d),
                  'lastDay':max_day,'maxMinutes':max_duration, 'consensus':multi_same_day,
                  'fishingNearby':fishing_nearby,
                  'evidenceType':'Vessel behaviour — not confirmed whale presence'})
    return sorted(output,key=lambda x:(-x['score'],x['lastDay']))


def infer_tour_registry(rows, now=None):
    now = now or datetime.now(timezone.utc)
    reviewed = fleet()
    blocked = excluded()
    grouped = {}
    for mmsi, ts, lat, lon, speed, name, kind in rows:
        if kind != 'candidate' or str(mmsi) in reviewed or mmsi in blocked:
            continue
        grouped.setdefault(mmsi, []).append((ts, lat, lon, speed, name))
    if not grouped:
        return {}
    with connect() as con:
        meta = {mmsi: (ship_type, length)
                for mmsi, ship_type, length in con.execute(
                    'SELECT mmsi,ship_type,length FROM vessel_meta')}
    inferred = {}
    for mmsi, samples in grouped.items():
        typ, length = meta.get(mmsi, (None, None))
        if typ not in CANDIDATE_TYPES:
            continue
        last = max(samples, key=lambda item: item[0])
        age = (now - datetime.fromisoformat(last[0].replace('Z', '+00:00'))).total_seconds() / 3600
        if not (0 <= age <= 24):
            continue
        v = {'mmsi': mmsi, 'ts': last[0], 'lat': last[1], 'lon': last[2],
             'speed': last[3], 'name': last[4], 'ship_type': typ, 'length': length}
        score, reasons = candidate_score(v, len(samples))
        if score >= 50:
            inferred[str(mmsi)] = {'name': last[4], 'inferred': True,
                                   'candidateScore': score, 'reasons': reasons}
    return inferred


def rank_search_areas(rows, reviewed_events, inferred_events, prey, sightings, now=None):
    now = now or datetime.now(timezone.utc)

    def event_time(event):
        return datetime.fromisoformat(event['day'] + 'T' + event['time'] + ':00+00:00')

    def recent(ts, hours):
        try:
            age = (now - datetime.fromisoformat(ts.replace('Z', '+00:00'))).total_seconds() / 3600
            return 0 <= age <= hours
        except (ValueError, TypeError):
            return False

    active_events = [dict(e, inferred=False) for e in reviewed_events if
                     not in_tromso_exclusion(e['lat'],e['lon']) and
                     0 <= (now - event_time(e)).total_seconds() <= 24 * 3600]
    active_events += [dict(e, inferred=True) for e in inferred_events if
                      not in_tromso_exclusion(e['lat'],e['lon']) and
                      0 <= (now - event_time(e)).total_seconds() <= 24 * 3600]
    areas = [{'lat': z['lat'], 'lon': z['lon'], 'events': z['events'],
              'kind': 'tour activity'}
             for z in cluster_events(active_events)]

    fishing_latest = {}
    for r in rows:
        if (r[6] == 'fishing' and not in_tromso_exclusion(r[2],r[3])
                and not near_harbor(r[2],r[3]) and r[4] is not None
                and 0.5 <= r[4] <= 5 and recent(r[1], 6)):
            if r[0] not in fishing_latest or r[1] > fishing_latest[r[0]][1]:
                fishing_latest[r[0]] = r
    fishing = list(fishing_latest.values())

    groups = []
    for row in sorted(fishing, key=lambda r: r[0]):
        nearby = next((group for group in groups if
                       haversine((row[2], row[3]), (group['lat'], group['lon'])) <= 4), None)
        if nearby is None:
            nearby = {'lat': row[2], 'lon': row[3], 'rows': []}
            groups.append(nearby)
        nearby['rows'].append(row)
        n = len(nearby['rows'])
        nearby['lat'] = sum(r[2] for r in nearby['rows']) / n
        nearby['lon'] = sum(r[3] for r in nearby['rows']) / n
    for group in groups:
        if len(group['rows']) < 2:
            continue
        if any(haversine((group['lat'], group['lon']), (z['lat'], z['lon'])) <= 6
               for z in areas):
            continue
        areas.append({'lat': round(group['lat'], 5), 'lon': round(group['lon'], 5),
                      'events': [], 'kind': 'fishing activity'})

    for report in sightings:
        if not recent(report.get('time'), 24):
            continue
        try:
            place = (float(report['lat']), float(report['lon']))
        except (KeyError, TypeError, ValueError):
            continue
        if not sea_point(*place) or in_tromso_exclusion(*place):
            continue
        if not any(haversine(place, (z['lat'], z['lon'])) <= 6 for z in areas):
            areas.append({'lat': place[0], 'lon': place[1],
                          'events': [], 'kind': 'whale report'})

    ranked = []
    for area in areas:
        lat, lon, events = area['lat'], area['lon'], area['events']
        nearby_fishing = [r for r in fishing if haversine((lat, lon), (r[2], r[3])) <= 6]
        reviewed_ids = {e['mmsi'] for e in events if not e.get('inferred')}
        inferred_ids = {e['mmsi'] for e in events if e.get('inferred')}
        proxy_ids = {e['mmsi'] for e in events if not e.get('inferred')
                     and e.get('encounterProxy')}
        event_times = [event_time(e) for e in events]
        ages = [(now - t).total_seconds() / 3600 for t in event_times]
        ages += [(now - datetime.fromisoformat(r[1].replace('Z', '+00:00'))).total_seconds() / 3600
                 for r in nearby_fishing]
        reports = []
        for kind, items in [('whale', sightings), ('herring', prey)]:
            for item in items:
                if (recent(item.get('time'), 24)
                        and haversine((lat, lon), (item['lat'], item['lon'])) <= 8):
                    reports.append(kind)
                    ages.append((now-datetime.fromisoformat(item['time'].replace('Z','+00:00'))).total_seconds()/3600)
        age_hours = max(0, min(ages)) if ages else 1000

        score = (min(75, 35 * len(proxy_ids) + 8 * len(reviewed_ids - proxy_ids))
                 + min(28, 14 * len(inferred_ids))
                 + min(22, 7 * len(nearby_fishing))
                 + min(76, 38 * reports.count('whale'))
                 + min(6, 3 * reports.count('herring')))
        score = round(score * max(.25, 1 - age_hours / 30))
        if not reviewed_ids and not inferred_ids:
            score = min(score, 40)
        elif not reviewed_ids:
            score = min(score, 65)
        if area['kind'] == 'fishing activity' and not reports.count('whale'):
            score = min(score, 12)

        reasons = []
        if proxy_ids:
            reasons.append(str(len(proxy_ids)) + ' vessel(s) stopped or circled; possible animal encounter')
        if reviewed_ids - proxy_ids:
            reasons.append(str(len(reviewed_ids - proxy_ids)) + ' vessel(s) slowed; behaviour less specific')
        if inferred_ids:
            reasons.append(str(len(inferred_ids)) + ' inferred tour vessel(s) with slow activity')
        if nearby_fishing:
            reasons.append(str(len(nearby_fishing)) + ' fishing vessel(s) nearby; species unknown')
        if reports:
            reasons.append(str(len(reports)) + ' recent unverified wildlife/prey report(s)')
        if not reasons:
            continue
        ranked.append({
            'lat': round(lat, 5), 'lon': round(lon, 5), 'score': score,
            'level': 'high' if score >= 65 and reviewed_ids else ('medium' if score >= 35 else 'low'),
            'kind': area['kind'], 'ageHours': round(age_hours, 1),
            'reviewedTourVessels': len(reviewed_ids),
            'encounterProxyVessels': len(proxy_ids),
            'inferredTourVessels': len(inferred_ids),
            'fishingVessels': len(nearby_fishing),
            'herringReports': reports.count('herring'),
            'whaleReports': reports.count('whale'),
            'reasons': reasons,
            'evidenceType': 'Heuristic search priority, not predicted whale probability',
            'bathymetry': 'Visual context only; no validated depth value'
        })
    return sorted(ranked, key=lambda a: (-a['score'], a['ageHours']))


def apply_environment_forecasts(areas, now, horizon):
    """Use validated six-hour encounter predictions with cached local sea forecasts.

    No network requests on slider movement; unsupported areas keep historic scores.
    Future slots are conditional on the latest known boat/search context.
    """
    try:
        artifact = json.loads(ENCOUNTER_MODEL_FILE.read_text(encoding='utf-8'))
        trained = datetime.fromisoformat(artifact['trainedAt'].replace('Z', '+00:00'))
        if not artifact.get('behaviorOnly') or not artifact['status']['validated'] or not 0 <= (now-trained).total_seconds() <= 30*86400:
            return
        target = now + timedelta(hours=horizon)
        for name, point in OCEAN_POINTS.items():
            cache = json.loads((OCEAN_CACHE / f'{name}.json').read_text(encoding='utf-8')) if (OCEAN_CACHE / f'{name}.json').exists() else None
            if not cache:
                continue
            updated = datetime.fromisoformat(cache['model']['properties']['meta']['updated_at'].replace('Z', '+00:00'))
            if not 0 <= (now-updated).total_seconds() <= 24*3600:
                continue
            ocean = ocean_summary(name, cache, False)
            if ocean['modelDistanceKm'] > 10 or not ocean['hours']:
                continue
            row = min(ocean['hours'], key=lambda r:abs((datetime.fromisoformat(r['time'].replace('Z','+00:00'))-target).total_seconds()))
            if abs((datetime.fromisoformat(row['time'].replace('Z','+00:00'))-target).total_seconds()) > 3600:
                continue
            with connect() as con:
                sample = con.execute('SELECT issued_at,features_json FROM forecast_samples WHERE area=? ORDER BY issued_at DESC LIMIT 1', (name,)).fetchone()
            if not sample or not 0 <= (now-datetime.fromisoformat(sample[0].replace('Z','+00:00'))).total_seconds() <= 6*3600:
                continue
            features = json.loads(sample[1])
            direction = math.radians(row['currentDirectionDeg'])
            hour = target.hour + target.minute/60
            day = target.timetuple().tm_yday
            features.update(wave_height_m=row['waveHeightM'], current_speed_ms=row['currentSpeedMs'],
                            current_east_ms=row['currentSpeedMs']*math.sin(direction),
                            current_north_ms=row['currentSpeedMs']*math.cos(direction), water_temp_c=row['waterTempC'],
                            season_sin=math.sin(2*math.pi*day/365.25), season_cos=math.cos(2*math.pi*day/365.25),
                            hour_sin=math.sin(2*math.pi*hour/24), hour_cos=math.cos(2*math.pi*hour/24))
            if not all(math.isfinite(float(features[key])) for key in predictive_model.FEATURES):
                continue
            score = round(100*predictive_model.predict(artifact['model'], features), 1)
            for area in areas:
                if haversine(point, (area['lat'], area['lon'])) > 8:
                    continue
                area.update(score=round(score), modelScore=score, unscored=False,
                            environmentUsed=True, forecastWindowHours=6,
                            forecastStart=target.isoformat(), modelGeneratedAt=artifact['trainedAt'],
                            level='high' if score>=65 else 'medium' if score>=35 else 'low')
                area.pop('confidence', None)
                area['reasons'].append('Validated sea-condition encounter model; next six hours from selected time')
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        return


def merge_model_areas(live_areas, now=None, horizon=0):
    """Rank live evidence alongside time-tested historic encounter candidates."""
    now = now or datetime.now(timezone.utc)
    ranked = [dict(area, reasons=list(area.get('reasons', []))) for area in live_areas
              if not in_tromso_exclusion(area['lat'], area['lon'])]
    path = DATA / 'historic_spatial_model.json'
    if not path.exists():
        return ranked
    try:
        artifact = json.loads(path.read_text(encoding='utf-8'))
        generated = datetime.fromisoformat(artifact['generatedAt'].replace('Z', '+00:00'))
        if not artifact['evaluation']['validated'] or not 0 <= (now-generated).total_seconds() <= 72*3600:
            return ranked
        forecast_hour = horizon + max(0, round((now-generated).total_seconds()/3600))
        candidates = artifact.get('forecastAreas', {}).get(str(forecast_hour),
                        artifact['candidateAreas'] if horizon == 0 else [])
    except (OSError, ValueError, KeyError, TypeError):
        return ranked
    for candidate in candidates:
        lat, lon = candidate['lat'], candidate['lon']
        if in_tromso_exclusion(lat, lon) or near_harbor(lat, lon):
            continue
        model_score = candidate['modelScore']
        bins = artifact['evaluation'].get('reliabilityBins', [])
        confidence = bins[min(4,int(model_score/20))] if len(bins)==5 else None
        existing = next((area for area in ranked
                         if haversine((lat, lon), (area['lat'], area['lon'])) <= 6), None)
        if existing:
            existing['modelScore'] = model_score
            existing['confidence'] = confidence
            existing['modelGeneratedAt'] = artifact['generatedAt']
            existing['activityScore'] = existing['score']
            existing['score'] = round(model_score)
            existing['level'] = ('high' if existing['score'] >= 65 else
                                 'medium' if existing['score'] >= 35 else 'low')
            existing['reasons'].append('Historic movement model adds seasonal context')
            continue
        ranked.append({'lat':lat, 'lon':lon, 'score':round(model_score),
                       'modelScore':model_score, 'confidence':confidence, 'modelGeneratedAt':artifact['generatedAt'],
                       'level':'medium' if model_score >= 35 else 'low',
                       'kind':'model habitat', 'ageHours':None,
                       'reviewedTourVessels':0, 'encounterProxyVessels':0,
                       'inferredTourVessels':0, 'fishingVessels':0,
                       'herringReports':0, 'whaleReports':0,
                       'priorEncounters14d':candidate['priorEncounters14d'],
                       'reasons':['Seasonal and historic vessel movement pattern; no current boat cluster here'],
                       'evidenceType':'Modelled tour encounter if visited; not verified whale presence',
                       'bathymetry':'No numerical depth used'})
    for area in ranked:
        if 'modelScore' not in area:
            area['activityScore'] = area['score']
            area['score'] = 0
            area['unscored'] = True
    apply_environment_forecasts(ranked, now, horizon)
    return sorted(ranked, key=lambda area:(area.get('unscored', False), -area['score'],
                  area['ageHours'] if area['ageHours'] is not None else 1000))


_OBSERVATION_CACHE = {}
_OBSERVATION_LOCK = threading.Lock()


def observation_context(window='14'):
    with connect() as con:version=con.execute('SELECT MAX(rowid) FROM positions').fetchone()[0]
    key=(str(DB),window,version,int(time.time()//300))
    with _OBSERVATION_LOCK:
        if key in _OBSERVATION_CACHE:return _OBSERVATION_CACHE[key]
        if window=='all':clause,args='',()
        else:
            try:days=max(1,min(365,int(window)))
            except ValueError:days=14
            since=(datetime.now(timezone.utc)-timedelta(days=days)).isoformat().replace('+00:00','Z')
            clause,args=' WHERE ts>=?',(since,)
        index=' INDEXED BY ix_positions_ts' if clause else ''
        with connect() as con:
            rows=con.execute('SELECT mmsi,ts,lat,lon,speed,vessel FROM positions'+index+clause+' ORDER BY mmsi,ts',args).fetchall()
        events=events_from_points(rows,None)
        result=(events,len(rows),len({r[0] for r in rows}))
        if len(_OBSERVATION_CACHE)>=3:_OBSERVATION_CACHE.pop(next(iter(_OBSERVATION_CACHE)))
        _OBSERVATION_CACHE[key]=result
        return result


def query_analysis(window='14', horizon=0):
    saved,point_count,vessel_count=observation_context(window)
    events=[dict(e) for e in saved]
    inferred_fleet, inferred_events = {}, []
    for event in events:
        event['fishingNearbyIds'] = []
    zones = cluster_events(events)
    now = datetime.now(timezone.utc)
    for zone in zones:
        latest = max(datetime.fromisoformat(e['day'] + 'T' + e['time'] + ':00+00:00') for e in zone['events'])
        zone['ageHours'] = round(max(0, (now-latest).total_seconds()/3600), 1)
        zone['stale'] = zone['ageHours'] > 6
    prey = []
    for zone in zones:
        event_times=[datetime.fromisoformat(e['day']+'T'+e['time']+':00+00:00') for e in zone['events']]
        zone['herringReports'] = sum(1 for report in prey if
            haversine((zone['lat'],zone['lon']),(report['lat'],report['lon']))<=10 and
            any(abs((datetime.fromisoformat(report['time'].replace('Z','+00:00'))-t).total_seconds())<=86400 for t in event_times))
    priority = merge_model_areas(rank_search_areas([], events, inferred_events,
                                                   prey, read_sightings()), now, horizon)
    return {'events':events,'zones':zones,
            'inferredEvents':inferred_events,'inferredTourCount':len(inferred_fleet),
            'inferredTourMmsi':[int(mmsi) for mmsi in inferred_fleet],
            'searchAreas':priority,
            'trackedPoints':point_count,
            'trackedVessels':vessel_count,'window':window}


def store_priority_snapshot(captured, source):
    """Keep the original dated AIS ranking for later prospective evaluation."""
    with connect() as con:
        last = con.execute('SELECT MAX(generated_at) FROM priority_snapshots').fetchone()[0]
    if last and (captured - datetime.fromisoformat(last)).total_seconds() < 15 * 60:
        return False
    areas = query_analysis('1')['searchAreas']
    with connect() as con:
        con.execute('INSERT OR IGNORE INTO priority_snapshots VALUES(?,?,?,?)',
                    (captured.isoformat(), source,
                     'Relative AIS search priority; not whale presence or encounter probability',
                     json.dumps(areas, ensure_ascii=False, allow_nan=False)))
    return True


def read_sightings():
    return json.loads(SIGHTINGS_FILE.read_text()) if SIGHTINGS_FILE.exists() else []


def read_prey():
    return json.loads(PREY_FILE.read_text()) if PREY_FILE.exists() else []


def write_json_atomic(path, value, *, indent=2):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                         prefix=f'.{path.name}.', delete=False) as output:
            temporary = Path(output.name)
            json.dump(value, output, indent=indent, ensure_ascii=False, allow_nan=False)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def save_report(kind, obj):
    lat, lon = float(obj['lat']), float(obj['lon'])
    if not valid_coordinates(lat, lon):
        raise ValueError('Invalid map coordinates.')
    request_id = str(obj.get('requestId', ''))
    if request_id and not re.fullmatch(r'[A-Za-z0-9-]{10,64}', request_id):
        raise ValueError('Invalid report ID')
    item = {'lat': lat, 'lon': lon, 'time': datetime.now(timezone.utc).isoformat(),
            'note': str(obj.get('note', ''))[:300],
            'source': 'User-reported; not independently verified'}
    if request_id:
        item['requestId'] = request_id
    if kind == 'herring':
        item['species'] = 'Herring'
        item['source'] = 'User-reported fish observation; unverified'
        path, key, read = PREY_FILE, 'prey', read_prey
    elif kind == 'whale':
        item['species'] = str(obj.get('species', 'Unknown'))[:50]
        path, key, read = SIGHTINGS_FILE, 'sighting', read_sightings
    else:
        raise ValueError('Invalid report type')
    with LOCK:
        observations = read()
        if request_id:
            existing = next((row for row in observations if row.get('requestId') == request_id), None)
            if existing:
                return {key: existing, 'duplicate': True}
        observations.append(item)
        write_json_atomic(path, observations)
    return {key: item, 'duplicate': False}


def get_candidates():
    reg = fleet()
    excluded_ids = excluded()
    with connect() as con:
        rows = con.execute('''SELECT p.mmsi, MAX(p.ts), COUNT(*),m.ship_type,m.length
            FROM positions p JOIN vessel_meta m ON m.mmsi=p.mmsi
            WHERE (m.ship_type BETWEEN 40 AND 49 OR m.ship_type BETWEEN 60 AND 69)
            GROUP BY p.mmsi ORDER BY MAX(p.ts) DESC''').fetchall()
        candidates = []
        for mmsi, _, count, ship_type, length in rows:
            if str(mmsi) in reg or mmsi in excluded_ids:
                continue
            last = con.execute('SELECT mmsi,ts,lat,lon,speed,vessel,kind FROM positions WHERE mmsi=? ORDER BY ts DESC LIMIT 1', (mmsi,)).fetchone()
            if last[6] != 'candidate':
                continue
            v = {'mmsi':mmsi,'ts':last[1],'lat':last[2],'lon':last[3],
                 'speed':last[4],'name':last[5], 'kind':'candidate', 'ship_type':ship_type, 'length':length}
            score, reasons = candidate_score(v, count)
            if score < 20:
                continue
            v.update({'candidateScore':score, 'reasons':reasons, 'samples':count})
            candidates.append(v)
    return sorted(candidates, key=lambda v:(-v['candidateScore'],v['name']))[:100]


def get_track(mmsi, hours=48):
    since = (datetime.now(timezone.utc)-timedelta(hours=max(1,min(24*365,hours)))).isoformat().replace('+00:00','Z') if hours != 0 else '2000-01-01T00:00:00Z'
    with connect() as con:
        count = con.execute('SELECT COUNT(*) FROM positions WHERE mmsi=? AND ts>=?', (mmsi,since)).fetchone()[0]
        step = max(1, math.ceil(count/1200))
        cursor = con.execute('SELECT ts,lat,lon,speed FROM positions WHERE mmsi=? AND ts>=? ORDER BY ts ASC', (mmsi,since))
        points = [{'ts': row[0], 'lat': row[1], 'lon': row[2], 'speed': row[3]}
                  for i,row in enumerate(cursor) if i%step==0]
    return points


def collector(server):
    while not server.stop_collection.is_set():
        try:
            if not INTERNET_AVAILABLE:
                pass
            elif LIVE_STREAM is None or not LIVE_STREAM.active():
                load_live()
            else:
                schedule_live_maintenance(datetime.now(timezone.utc), 'BarentsWatch AIS')
        except Exception as exc:
            print('[AIS]', str(exc))
        server.stop_collection.wait(LIVE_POLL_SECONDS)


def daily_maintenance(include_history=True):
    """One safe daily update; never overwrite a trained model without validation."""
    today = datetime.now(timezone.utc).date()
    with connect() as con:
        row = con.execute('SELECT completed_at FROM maintenance_state WHERE task=?',
                          ('daily',)).fetchone()
    if row and datetime.fromisoformat(row[0]).date() >= today:
        return False
    for area in OCEAN_POINTS:
        try:
            capture_forecast_sample(area,ocean_forecast(area))
        except (OSError,ValueError,KeyError,urllib.error.URLError) as exc:
            print('[OCEAN]',area,type(exc).__name__,str(exc))
    if include_history and barentswatch_configured():
        from backfill_historic import backfill
        days = min(13,max(2,(today-datetime.fromisoformat(row[0]).date()).days+1)) if row else 13
        backfill(days)
    import environment_learning
    environment_learning.label_finished()
    environment_learning.train()
    label_finished_forecasts()
    status = retrain_encounter_model()
    try:
        from train_historic import train_and_save
        train_and_save()
    except (OSError, ValueError, sqlite3.Error) as exc:
        print('[SPATIAL MODEL]', type(exc).__name__, str(exc))
    with connect() as con:
        con.execute('''INSERT INTO maintenance_state(task,completed_at) VALUES(?,?)
            ON CONFLICT(task) DO UPDATE SET completed_at=excluded.completed_at''',
            ('daily',datetime.now(timezone.utc).isoformat()))
    print('[MODEL]',status['usable'],'outcomes; validated:',status['validated'])
    return True


def environment_tick():
    import environment, environment_learning
    environment.refresh()
    environment_learning.capture()
    environment_learning.label_finished()
    environment_learning.apply_reports()
    environment_learning.train_if_due()


def environmental_loop():
    while True:
        try:environment_tick()
        except Exception as exc:print('[ENVIRONMENT]',type(exc).__name__,str(exc))
        time.sleep(3600)


def maintenance_loop(server):
    while not server.stop_collection.is_set():
        try:
            if INTERNET_AVAILABLE:
                environment_tick()
                daily_maintenance()
        except Exception as exc:
            print('[MAINTENANCE]',type(exc).__name__,str(exc))
        server.stop_collection.wait(3600)




def get_map_tile(z, x, y, referer=None):
    if not 5 <= z <= 14 or not 0 <= x < 2 ** z or not 0 <= y < 2 ** z:
        raise ValueError('Map tile coordinates outside the permitted range')
    path = MAP_TILE_CACHE / str(z) / str(x) / f'{y}.png'
    origin = 'http://127.0.0.1:8765/'
    if referer:
        referrer = urlsplit(referer)
        if referrer.scheme == 'http' and re.fullmatch(r'(?:127\.0\.0\.1|localhost)(?::[0-9]{1,5})?', referrer.netloc):
            origin = f'http://{referrer.netloc}/'
    request = urllib.request.Request(f'https://tile.openstreetmap.org/{z}/{x}/{y}.png',headers={
        'User-Agent':'WhaleSpotter/0.8.5 (+https://github.com/CarlAlbertCode/WhaleSpotter)',
        'Referer':origin, 'Accept':'image/png'})
    return TILE_STORE.get(path,request,online=INTERNET_AVAILABLE)



def get_depth_tile(z, x, y):
    if not 5 <= z <= 14 or not 0 <= x < 2 ** z or not 0 <= y < 2 ** z:
        raise ValueError('Invalid depth tile')
    path = DEPTH_TILE_CACHE / str(z) / str(x) / f'{y}.png'
    half = 20037508.342789244
    size = 2 * half / (2 ** z)
    xmin, xmax = -half + x * size, -half + (x + 1) * size
    ymax, ymin = half - y * size, half - (y + 1) * size
    params = urlencode({
        'SERVICE':'WMS','VERSION':'1.1.1','REQUEST':'GetMap',
        'LAYERS':'emodnet:mean_multicolour','STYLES':'',
        'FORMAT':'image/png','TRANSPARENT':'TRUE',
        'SRS':'EPSG:3857','WIDTH':'256','HEIGHT':'256',
        'BBOX':f'{xmin},{ymin},{xmax},{ymax}'
    })
    request = urllib.request.Request(
        'https://ows.emodnet-bathymetry.eu/wms?' + params,
        headers={'User-Agent':'WhaleSpotter/3.0 (+https://github.com/CarlAlbertCode/WhaleSpotter)',
                 'Accept':'image/png'})
    return TILE_STORE.get(path,request,online=INTERNET_AVAILABLE)



class Handler(BaseHTTPRequestHandler):
    timeout = 20

    def log_message(self, fmt, *args):
        pass

    def end_headers(self):
        self.send_header('Referrer-Policy', 'same-origin')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
        super().end_headers()

    def reply(self, data, code=200):
        blob=json.dumps(data,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode('utf-8')
        compressed=len(blob)>2048 and 'gzip' in self.headers.get('Accept-Encoding','')
        if compressed:blob=gzip.compress(blob,compresslevel=1)
        self.send_response(code)
        self.send_header('Content-Type','application/json; charset=utf-8')
        if compressed:
            self.send_header('Content-Encoding','gzip')
            self.send_header('Vary','Accept-Encoding')
        self.send_header('Cache-Control','no-store')
        self.send_header('Content-Length',str(len(blob)))
        self.end_headers()
        self.wfile.write(blob)

    def authorized(self, path):
        host = self.headers.get('Host', '')
        port = self.server.server_port
        hosts = {f'127.0.0.1:{port}', f'localhost:{port}'}
        if port == 80:
            hosts.update(('127.0.0.1', 'localhost'))
        origin = self.headers.get('Origin')
        if (host not in hosts
                or self.headers.get('Sec-Fetch-Site') not in (None, 'none', 'same-origin')
                or (origin is not None and origin != 'http://' + host)):
            self.send_error(403, 'Open WhaleSpotter on this device')
            return False
        token = getattr(self.server, 'session_token', None)
        self.set_session_cookie = False
        if not token:
            return True
        for part in self.headers.get('Cookie', '').split(';'):
            key, _, value = part.strip().partition('=')
            if key == 'ws' and value.isascii() and hmac.compare_digest(value, token):
                return True
        if self.command == 'GET' and path in ('/', '/index.html'):
            candidate = self.headers.get('X-WhaleSpotter-Session', '')
            if candidate.isascii() and hmac.compare_digest(candidate, token):
                self.set_session_cookie = True
                return True
        self.send_error(403, 'Open WhaleSpotter from its app')
        return False

    def do_GET(self):
        path, _, search = self.path.partition('?')
        if not self.authorized(path):
            return
        query = parse_qs(search)
        if path=='/api/fishing-activity':
            self.reply(__import__('fishing_activity').map_data(datetime.now(timezone.utc)));return
        if path in ('/app.js','/ui-icons.js','/heat-worker.js','/map-core.js','/tile-loader.js','/live-vessels.js','/app.css','/map.css','/language.js','/favicon.svg'):
            pathfile = ROOT / path.lstrip('/')
            blob = pathfile.read_bytes()
            self.send_response(200)
            self.send_header('Content-Type', 'application/javascript; charset=utf-8'
                             if path.endswith('.js') else 'image/svg+xml'
                             if path.endswith('.svg') else 'text/css; charset=utf-8')
            self.send_header('Cache-Control','no-store')
            self.send_header('Content-Length',str(len(blob)))
            self.end_headers()
            self.wfile.write(blob)
            return
        depth_match=re.fullmatch(r'/map/depth/(\d{1,2})/(\d{1,6})/(\d{1,6})\.png',path)
        if depth_match:
            try:
                z, x, y = (int(value) for value in depth_match.groups())
                if not 5 <= z <= 14 or not 0 <= x < 2 ** z or not 0 <= y < 2 ** z:
                    raise ValueError('Invalid bathymetry tile coordinates')
                blob=get_depth_tile(z, x, y)
                self.send_response(200)
                self.send_header('Content-Type','image/png')
                self.send_header('Cache-Control',TILE_STORE.cache_control(DEPTH_TILE_CACHE / str(z) / str(x) / f'{y}.png'))
                self.send_header('Content-Length',str(len(blob)))
                self.end_headers()
                self.wfile.write(blob)
            except ValueError:
                self.send_error(400,'Invalid bathymetry tile coordinates')
            except Exception as error:
                print('[DEPTH]',type(error).__name__,str(error))
                self.send_error(502,'Bathymetry provider unavailable')
            return
        tile_match=re.fullmatch(r'/map/tiles/(\d{1,2})/(\d{1,6})/(\d{1,6})\.png',path)
        if tile_match:
            try:
                z, x, y = (int(value) for value in tile_match.groups())
                if not 5 <= z <= 14 or not 0 <= x < 2 ** z or not 0 <= y < 2 ** z:
                    raise ValueError('Invalid tile coordinates')
                blob=get_map_tile(z, x, y, referer=self.headers.get('Referer'))
                self.send_response(200)
                self.send_header('Content-Type','image/png')
                self.send_header('Cache-Control',TILE_STORE.cache_control(MAP_TILE_CACHE / str(z) / str(x) / f'{y}.png'))
                self.send_header('Content-Length',str(len(blob)))
                self.end_headers()
                self.wfile.write(blob)
            except ValueError:
                self.send_error(400,'Invalid tile coordinates')
            except Exception as error:
                print('[MAP]',type(error).__name__,str(error))
                self.send_error(502,'Map tile provider unavailable')
            return
        if path in ('/','/index.html'):
            blob=(ROOT/'index.html').read_bytes()
            self.send_response(200); self.send_header('Content-Type','text/html; charset=utf-8')
            self.send_header('Content-Security-Policy',
                             "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                             "object-src 'none'; frame-src 'none'; frame-ancestors 'none'; "
                             "base-uri 'none'; form-action 'self'")
            if self.set_session_cookie:
                self.send_header('Set-Cookie', 'ws='+self.server.session_token+
                                 '; HttpOnly; SameSite=Strict; Path=/')
            self.send_header('Cache-Control','no-store')
            self.send_header('Content-Length',str(len(blob)));self.end_headers();self.wfile.write(blob)
            return
        if path=='/api/bootstrap':
            self.reply({'fleet':fleet(), 'sightings':read_sightings(), 'prey':read_prey(),
                        'research':json.loads(RESEARCH_FILE.read_text(encoding='utf-8')),
                        'feed':dict(FEED_STATUS), 'live':saved_live(), 'aisSettings':ais_settings_status(),'fishingSettings':__import__('fishing_activity').status()})
            return
        if path=='/api/heatmap-preview':
            cached=None
            for name in ('heatmap_preview.bin', 'heatmap_seed.bin'):
                try:
                    with gzip.open(DATA/name,'rt') as f:value=json.load(f)
                    age=(datetime.now(timezone.utc)-datetime.fromisoformat(value['forecastAt'])).total_seconds()
                    if 0<=age<=48*3600 and value.get('cells'):
                        cached=value;break
                except (OSError,EOFError,ValueError,KeyError):pass
            self.reply({'heatmap':cached});return
        if path=='/api/forecast':
            import forecast_jobs, habitat, norway_forecast
            if query.get('id'):
                status=forecast_jobs.jobs.status(query['id'][0],query.get('result',['0'])[0]=='1')
                self.reply(status or {'error':'Forecast job expired'},200 if status else 404);return
            try:
                horizon=max(0,min(24,int(query.get('horizon',['0'])[0])))
                species=query.get('species',['both'])[0]
                window=query.get('window',['14'])[0]
                if species not in ('both','orca','humpback'):raise ValueError('Unknown species')
                if window not in ('1','3','14','all'):raise ValueError('Unknown evidence window')
                avoid,origin=habitat.parse_search_options(query)
                bounds=norway_forecast.parse_bounds(query)
            except ValueError as exc:
                self.reply({'error':str(exc)},400);return
            options={'horizon':horizon,'species':species,'window':window,'avoid':avoid,'origin':origin,'bounds':bounds}
            self.reply(forecast_jobs.jobs.request(options,forecast_jobs.revision(),query.get('retry',['0'])[0]=='1'));return
        if path=='/api/analyze':
            try:
                horizon = max(0, min(24, int(query.get('horizon', ['0'])[0])))
            except ValueError:
                self.reply({'error':'Invalid forecast hour'},400);return
            import habitat
            species=query.get('species',['both'])[0]
            try:
                avoid,origin=habitat.parse_search_options(query)
                if species not in ('both','orca','humpback'):raise ValueError('Unknown species')
            except ValueError as exc:
                self.reply({'error':str(exc)},400);return
            try:
                result=query_analysis(query.get('window',['14'])[0], horizon)
                if query.get('habitat',['0'])[0]=='1':
                    heat=habitat.cached_forecast(result['searchAreas'],result['events'],
                                                 datetime.now(timezone.utc),horizon,species,query.get('window',['14'])[0],avoid,origin)
                    result['heatmap']=heat
                    result['searchAreas']=heat['areas']
            except Exception as exc:
                print('[HEATMAP]',type(exc).__name__,str(exc)[:160])
                self.reply({'error':'Heatmap calculation failed. Please retry.','code':type(exc).__name__},503)
                return
            self.reply(result)
            FORECAST_READY.set()
            return
        if path=='/api/habitat-point':
            try:
                import environment
                lat,lon=float(query['lat'][0]),float(query['lon'][0])
                if not (68<=lat<=72 and 14<=lon<=27):raise ValueError('Choose water within the search area')
                horizon=max(0,min(24,int(query.get('horizon',['0'])[0])))
                self.reply(environment.point(lat,lon,datetime.now(timezone.utc)+timedelta(hours=horizon)))
            except (ValueError,KeyError,IndexError) as exc:self.reply({'error':str(exc)},400)
            return
        if path=='/api/candidates':
            self.reply({'candidates': get_candidates()});return
        if path=='/api/status':
            self.reply(dict(FEED_STATUS, pollSeconds=LIVE_POLL_SECONDS));return
        if path=='/api/model-status':
            self.reply(model_readiness());return
        if path=='/api/encounter-forecast':
            try:self.reply(encounter_forecast(query.get('area',['skjervoy'])[0]))
            except ValueError as exc:self.reply({'error':str(exc)},400)
            return
        if path=='/api/ocean':
            try:
                if 'lat' in query or 'lon' in query:
                    lat = round(float(query['lat'][0]), 3)
                    lon = round(float(query['lon'][0]), 3)
                    if not (60.0 <= lat <= 75.0 and 0.0 <= lon <= 40.0):
                        raise ValueError('Choose a point in the Norwegian Sea area')
                    point = (lat, lon)
                    area = f'point_{lat:.3f}_{lon:.3f}'
                    forecast = ocean_forecast(area, point)
                else:
                    area = query.get('area', ['skjervoy'])[0]
                    forecast = ocean_forecast(area)
                    try:
                        capture_forecast_sample(area,forecast)
                    except (OSError,sqlite3.Error,ValueError,KeyError) as exc:
                        print('[FORECAST SNAPSHOT]',type(exc).__name__,str(exc))
                self.reply(forecast)
            except (ValueError, KeyError, IndexError) as exc:
                self.reply({'error':str(exc)},400)
            except Exception:
                self.reply({'error':'Ocean forecast unavailable. Try again later.'},503)
            return
        if path=='/api/priority-snapshots':
            with connect() as con:
                rows = con.execute('''SELECT generated_at, source, evidence_type, areas_json
                    FROM priority_snapshots ORDER BY generated_at DESC LIMIT 100''').fetchall()
            self.reply({'snapshots':[{'generatedAt':row[0], 'source':row[1],
                                      'evidenceType':row[2], 'areas':json.loads(row[3])}
                                     for row in rows]});return
        if path=='/api/track':
            try:
                mmsi = int(query.get('mmsi',['0'])[0])
                hours = int(query.get('hours',['48'])[0])
                self.reply({'mmsi':mmsi, 'points':get_track(mmsi,hours)})
            except (ValueError, TypeError):
                self.reply({'error':'Invalid MMSI or hours'},400)
            return
        if path=='/api/live':
            try:self.reply(live_view(query.get('cursor',[None])[0], query.get('online',['1'])[0]!='0') if query.get('stream',['0'])[0]=='1' else load_live())
            except Exception:
                saved = saved_live()
                if saved:
                    self.reply(saved)
                else:
                    self.reply({'error':'Live AIS unavailable. No saved records.'},503)
            return
        self.reply({'error':'Unknown endpoint'},404)

    def do_POST(self):
        path = self.path.partition('?')[0]
        if not self.authorized(path):
            return
        if path not in ('/api/ais-settings', '/api/fishing-settings', '/api/import', '/api/fleet',
                        '/api/exclude', '/api/prey', '/api/sighting'):
            self.reply({'error':'Unknown endpoint'},404);return
        importing = path == '/api/import'
        if importing and getattr(self.server, 'session_token', None):
            self.reply({'error':'AIS file imports are available on desktop'},403);return
        filename = self.headers.get('X-Filename')
        if importing and not filename:
            self.reply({'error':'Choose an AIS file in the app'},400);return
        if not importing and self.headers.get_content_type() != 'application/json':
            self.reply({'error':'Expected a JSON request'},415);return
        lengths = self.headers.get_all('Content-Length', [])
        if (self.headers.get('Transfer-Encoding') is not None or len(lengths) != 1
                or not re.fullmatch(r'[0-9]{1,9}', lengths[0])):
            self.reply({'error':'Invalid request length'},400);return
        size = int(lengths[0])
        limit = IMPORT_LIMIT if importing else 8192
        if size > limit:
            message = ('File limit is 100 MB. Import a smaller AIS time window.' if importing
                       else 'Request is too large')
            self.reply({'error':message},413);return
        try:
            body = self.rfile.read(size)
            if len(body) != size:
                self.reply({'error':'Incomplete request'},400);return
            if path=='/api/ais-settings':
                result=save_ais_settings(json.loads(body))
            elif path=='/api/fishing-settings':
                result=__import__('fishing_activity').save_settings(json.loads(body))
                __import__('environment').start_refresh()
            elif path=='/api/import':
                result=import_ais(body,filename)
            elif path=='/api/fleet':
                obj=json.loads(body)
                mmsi=int(obj.get('mmsi'))
                name=str(obj.get('name','')).strip()[:80]
                if not (100000000<=mmsi<=999999999) or not name: raise ValueError('Supply a 9-digit MMSI and a vessel name.')
                with LOCK:
                    reg=fleet();reg[str(mmsi)]={'name':name,'operator':'User confirmed','verified':False,'reviewed':True}
                    write_json_atomic(FLEET_FILE, reg)
                result={'fleet':reg,'message':'Added. Verify the vessel is used for whale watching before trusting its behaviour.'}
            elif path=='/api/exclude':
                obj=json.loads(body)
                mmsi=int(obj['mmsi'])
                if not (100000000 <= mmsi <= 999999999): raise ValueError('Invalid MMSI')
                with LOCK:
                    ids=excluded();ids.add(mmsi)
                    write_json_atomic(EXCLUDED_FILE, sorted(ids))
                result={'excluded':mmsi}
            elif path=='/api/prey':
                result=save_report('herring',json.loads(body))
            elif path=='/api/sighting':
                result=save_report('whale',json.loads(body))
                def learn_report():
                    try:
                        import environment_learning
                        environment_learning.apply_reports()
                        environment_learning.train_if_due()
                    except Exception as exc:print('[REPORT LEARNING]',type(exc).__name__)
                threading.Thread(target=learn_report,daemon=True).start()
            self.reply(result)
        except (gzip.BadGzipFile, zipfile.BadZipFile, zlib.error, csv.Error, EOFError, UnicodeError):
            self.reply({'error':'Could not read this file. Check its format and try again.'},400)
        except (ValueError, KeyError, TypeError, OverflowError, AttributeError, RecursionError) as error:
            message = str(error) if type(error) is ValueError else 'Invalid request data'
            self.reply({'error':message},400)
        except OSError:
            self.reply({'error':'Could not read the request or save data'},500)
        except sqlite3.Error:
            self.reply({'error':'Could not save data to the local database'},500)


def main():
    if os.name == 'posix':
        os.umask(0o077)
    connect().close()
    port = int(os.getenv('WHALESPOTTER_PORT', '8765'))
    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    url = f'http://127.0.0.1:{server.server_port}'
    print('\nWhaleSpotter — local map')
    print('Open:',url)
    print('Data stays on this computer. Stop with Ctrl+C.')
    print('AIS is not a navigation or whale-position system.\n')
    server.stop_collection = threading.Event()
    if os.getenv('WHALESPOTTER_DISABLE_AUTO') != '1':
        threading.Thread(target=collector, args=(server,), daemon=True).start()
        threading.Thread(target=maintenance_loop, args=(server,), daemon=True).start()
    try:webbrowser.open(url)
    except Exception:pass
    try:server.serve_forever()
    except KeyboardInterrupt:print('\nStopped.')
    finally:
        server.stop_collection.set()
        if LIVE_STREAM is not None:LIVE_STREAM.stop()
        server.server_close()


if __name__=='__main__':main()
