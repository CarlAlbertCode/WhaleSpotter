"""Bounded, coordinate-based NorKyst subsets for regional terrain packs."""
import base64
import hashlib
import heapq
import json
import math
import re
import threading
import urllib.error
from collections import OrderedDict
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import environment
import grid_store
import wave_physics

DATA = Path(__file__).resolve().parent / 'data' / 'regional_environment'
SOURCE = 'https://thredds.met.no/thredds/dodsC/fou-hi/norkystv3_800m_m00_be'
SOURCE_URL = 'https://norkyst.github.io/model_doc/index.html'
SCHEMA = 1
TTL = 3 * 3600
STALE_TTL = 24 * 3600
MAX_SIDE = 128
MAX_CACHE_BYTES = 64 * 1024 * 1024
_LOCK = threading.Lock()
_SNAPSHOTS = OrderedDict()
_VARIABLES = ('temperature', 'salinity', 'u_eastward', 'v_northward',
              'Uwind_eastward', 'Vwind_northward')
_GRID_KEYS = ('north', 'west', 'dy', 'dx', 'height', 'width')


def _utc(value):
    if value.tzinfo is None:
        raise ValueError('Forecast times must include a timezone')
    return value.astimezone(timezone.utc)


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                     allow_nan=False).encode()).hexdigest()


def _read_json(path):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def _write_json(path, value):
    temp = path.with_suffix('.new')
    temp.write_text(json.dumps(value, separators=(',', ':'), allow_nan=False), encoding='utf-8')
    temp.replace(path)


def _age(value, now):
    try:
        return (now - datetime.fromisoformat(value['retrievedAt'])).total_seconds()
    except (KeyError, TypeError, ValueError):
        return float('inf')


def _block(text, name):
    found = re.search(r'\b' + re.escape(name) + r'\s*\{(.*?)\n\s*\}', text, re.S)
    if not found:
        raise ValueError('Missing source metadata: ' + name)
    return found[1]


def _projection(das):
    text = _block(das, 'projection_stere')
    names = ('straight_vertical_longitude_from_pole', 'latitude_of_projection_origin',
             'false_northing', 'false_easting', 'semi_major_axis', 'semi_minor_axis',
             'standard_parallel')
    values = {}
    for name in names:
        found = re.search(r'\b' + name + r'\s+([-+\d.eE]+)\s*;', text)
        if not found:
            raise ValueError('Incomplete polar projection metadata')
        values[name] = float(found[1])
    if ('"polar_stereographic"' not in text or
            values['latitude_of_projection_origin'] != 90 or
            not 0 < values['standard_parallel'] < 90 or
            not 6000000 < values['semi_minor_axis'] <= values['semi_major_axis'] < 7000000):
        raise ValueError('Unsupported source projection')
    return values


def project(lat, lon, projection):
    """Ellipsoidal north-polar stereographic (CF standard_parallel variant)."""
    a = projection['semi_major_axis']
    e = math.sqrt(1 - (projection['semi_minor_axis'] / a) ** 2)
    phi = math.radians(lat)
    phi_c = math.radians(projection['standard_parallel'])
    def t(angle):
        sine = math.sin(angle)
        return math.tan(math.pi / 4 - angle / 2) / ((1 - e * sine) / (1 + e * sine)) ** (e / 2)
    m_c = math.cos(phi_c) / math.sqrt(1 - e * e * math.sin(phi_c) ** 2)
    rho = a * m_c * t(phi) / t(phi_c)
    angle = math.radians(lon - projection['straight_vertical_longitude_from_pole'])
    return (projection['false_easting'] + rho * math.sin(angle),
            projection['false_northing'] - rho * math.cos(angle))


def _fetch_metadata(now):
    dds = environment.request_text(SOURCE + '.dds', 50000)
    das = environment.request_text(SOURCE + '.das', 100000)
    dims = {}
    for axis in ('X', 'Y', 'time'):
        found = re.search(r'\b' + axis + r'\[' + axis + r'\s*=\s*(\d+)\]', dds)
        if not found:
            raise ValueError('Missing source dimensions')
        dims[axis] = int(found[1])
    if min(dims.values()) < 2:
        raise ValueError('Incomplete source axes')
    start = max(0, dims['time'] - 500)
    axes = environment.ascii_query(SOURCE, f"X[0:{dims['X']-1}:{dims['X']-1}],"
        f"Y[0:{dims['Y']-1}:{dims['Y']-1}],time[{start}:1:{dims['time']-1}],depth[0:9:9]")
    if axes['depth']['values'] != [0., 50.]:
        raise ValueError('Ocean depth levels changed')
    projection = _projection(das)
    result = {'schema': SCHEMA, 'source': SOURCE, 'projection': projection,
              'width': dims['X'], 'height': dims['Y'], 'timeStart': start,
              'times': axes['time']['values'], 'retrievedAt': now.isoformat(),
              'packing': {name: environment.packing(das, name) for name in _VARIABLES}}
    for axis in ('X', 'Y'):
        text = _block(das, axis)
        if '"meter"' not in text:
            raise ValueError('Source axes are not in meters')
        first, last = axes[axis]['values']
        step = (last - first) / (dims[axis] - 1)
        if not 100 <= step <= 5000:
            raise ValueError('Unsupported source axis spacing')
        result[axis.lower() + 'Origin'] = first
        result[axis.lower() + 'Step'] = step
    result['signature'] = _digest({k: result[k] for k in
        ('schema', 'source', 'projection', 'width', 'height', 'xOrigin', 'xStep', 'yOrigin', 'yStep')})
    return result


def _valid_metadata(meta):
    try:
        keys = ('schema','source','projection','width','height','xOrigin','xStep','yOrigin','yStep')
        return (meta['schema'] == SCHEMA and meta['source'] == SOURCE and
                meta['signature'] == _digest({k:meta[k] for k in keys}) and
                0 < len(meta['times']) <= 500 and
                all(name in meta['packing'] for name in _VARIABLES))
    except (KeyError, ValueError, TypeError):
        return False


def _pack_grid(pack):
    g = pack.get('grid', pack)
    if any(k not in g for k in _GRID_KEYS):
        raise ValueError('Terrain grid metadata is incomplete')
    g = {k: g[k] for k in _GRID_KEYS}
    if (not all(isinstance(v, (int, float)) and math.isfinite(v) for v in g.values()) or
            g['dx'] <= 0 or g['dy'] <= 0 or
            g['height'] != int(g['height']) or g['width'] != int(g['width']) or
            not 0 < g['height'] * g['width'] <= 65536):
        raise ValueError('Invalid or oversized terrain grid')
    g['height'], g['width'] = int(g['height']), int(g['width'])
    south, east = g['north'] - g['height'] * g['dy'], g['west'] + g['width'] * g['dx']
    if not (-85 <= south < g['north'] <= 85 and -180 <= g['west'] < east <= 180):
        raise ValueError('Invalid terrain coordinates')
    if len(pack.get('cells', [])) > 40000:
        raise ValueError('Too many active terrain cells')
    return g


def _coordinate(g, cell):
    return g['north'] - (cell[0] + .5) * g['dy'], g['west'] + (cell[1] + .5) * g['dx']


def _source_position(lat, lon, meta):
    x, y = project(lat, lon, meta['projection'])
    return (x - meta['xOrigin']) / meta['xStep'], (y - meta['yOrigin']) / meta['yStep']


def _window(g, meta):
    points = []
    for i in range(17):
        lat = g['north'] - g['height'] * g['dy'] * i / 16
        lon = g['west'] + g['width'] * g['dx'] * i / 16
        points.extend(((lat, g['west']), (lat, g['west'] + g['width'] * g['dx']),
                       (g['north'], lon), (g['north'] - g['height'] * g['dy'], lon)))
    coordinates = [_source_position(lat, lon, meta) for lat, lon in points]
    xs, ys = zip(*coordinates)
    if max(xs) < 0 or min(xs) > meta['width'] - 1 or max(ys) < 0 or min(ys) > meta['height'] - 1:
        return None
    stride = 1
    while True:
        quantum = stride * 8
        x0 = max(0, math.floor((min(xs) - stride) / quantum) * quantum)
        y0 = max(0, math.floor((min(ys) - stride) / quantum) * quantum)
        x1 = min(meta['width'] - 1, math.ceil((max(xs) + stride) / quantum) * quantum)
        y1 = min(meta['height'] - 1, math.ceil((max(ys) + stride) / quantum) * quantum)
        width, height = (x1 - x0) // stride + 1, (y1 - y0) // stride + 1
        if max(width, height) <= MAX_SIDE:
            break
        stride *= 2
    return {'x0': x0, 'x1': x0 + (width - 1) * stride,
            'y0': y0, 'y1': y0 + (height - 1) * stride,
            'width': width, 'height': height, 'stride': stride,
            'sampleSpacingM': max(meta['xStep'], meta['yStep']) * stride}


def _time_indices(meta, now):
    block = math.floor(now.timestamp() / TTL) * TTL
    first_time, last_time = block - TTL, block + 9 * TTL
    times = meta['times']
    if not times or now.timestamp() < times[0] - 3600 or now.timestamp() > times[-1] + 3600:
        raise ValueError('Source forecast does not cover today')
    first = max(0, next((i for i, value in enumerate(times) if value >= first_time), len(times) - 1))
    last = max(first, max((i for i, value in enumerate(times) if value <= last_time), default=first))
    indices = list(range(first, last + 1, 3))
    if len(indices) > 11 or any(abs(times[b] - times[a] - TTL) > 60 for a, b in zip(indices, indices[1:])):
        raise ValueError('Unexpected forecast time spacing')
    return indices


def _fetch_snapshot(meta, region, signature, now, progress):
    indices = _time_indices(meta, now)
    ts = f"[{meta['timeStart'] + indices[0]}:3:{meta['timeStart'] + indices[-1]}]"
    box = f"[{region['y0']}:{region['stride']}:{region['y1']}][{region['x0']}:{region['stride']}:{region['x1']}]"
    fields = {}
    for i, name in enumerate(_VARIABLES):
        progress('environment', i, len(_VARIABLES))
        deep = not name.startswith(('Uwind', 'Vwind'))
        query = name + ts + ('[0:9:9]' if deep else '') + box
        values = environment.ascii_query(SOURCE, query)[name + '.' + name]
        expected = [len(indices)] + ([2] if deep else []) + [region['height'], region['width']]
        if values['shape'] != expected:
            raise ValueError('Unexpected regional ocean subset shape')
        fields[name] = grid_store.Values(grid_store.compact(environment.unpack(values['values'], meta['packing'][name])))
    progress('environment', len(_VARIABLES), len(_VARIABLES))
    return {'schema': SCHEMA, 'source': SOURCE, 'sourceSignature': meta['signature'],
            'regionSignature': signature, 'region': region, 'retrievedAt': now.isoformat(),
            'times': [datetime.fromtimestamp(meta['times'][i], timezone.utc).isoformat() for i in indices],
            'fields': fields}


def _valid_snapshot(snapshot, meta, region, signature):
    if (snapshot.get('schema') != SCHEMA or snapshot.get('source') != SOURCE or
            snapshot.get('sourceSignature') != meta['signature'] or
            snapshot.get('regionSignature') != signature or snapshot.get('region') != region):
        return False
    try:
        times = [datetime.fromisoformat(value).timestamp() for value in snapshot.get('times', [])]
    except (ValueError, TypeError):
        return False
    if any(abs(b-a-TTL) > 60 for a,b in zip(times,times[1:])):
        return False
    n = region['height'] * region['width'] * len(times)
    return n > 0 and all(len(snapshot.get('fields', {}).get(name, [])) == n *
                        (1 if name.startswith(('Uwind', 'Vwind')) else 2) for name in _VARIABLES)


def _cached_snapshot(directory, meta, region, signature, now):
    cache_key = (str(directory.resolve()), signature)
    memory = _SNAPSHOTS.get(cache_key)
    if memory and _valid_snapshot(memory, meta, region, signature) and 0 <= _age(memory, now) <= STALE_TTL:
        _SNAPSHOTS.move_to_end(cache_key)
        return memory
    for path in sorted(directory.glob(signature + '-*.bin'), reverse=True):
        try:
            snapshot = grid_store.read(path)
            if _valid_snapshot(snapshot, meta, region, signature) and 0 <= _age(snapshot, now) <= STALE_TTL:
                _remember(directory, signature, snapshot)
                return snapshot
        except (OSError, ValueError, KeyError, EOFError):
            continue
    return None


def _remember(directory, signature, snapshot):
    key = (str(directory.resolve()), signature)
    _SNAPSHOTS[key] = snapshot
    _SNAPSHOTS.move_to_end(key)
    while len(_SNAPSHOTS) > 2:
        _SNAPSHOTS.popitem(last=False)


def _bracket(snapshot, at, now):
    times = snapshot.get('times', [])
    if not times:
        return None
    try:
        if not datetime.fromisoformat(times[0]) <= at <= datetime.fromisoformat(times[-1]):
            return None
        return environment.time_bracket(snapshot, at, now, STALE_TTL)
    except (ValueError, TypeError, KeyError):
        return None


def _retry_delay(error, now, previous):
    delay = min(3 * 3600, 60 * 2 ** min(7, int(previous.get('failures', 0))))
    if isinstance(error, urllib.error.HTTPError):
        retry = error.headers.get('Retry-After') if error.headers else None
        if retry:
            try:
                delay = max(delay, float(retry))
            except ValueError:
                try:
                    delay = max(delay, (parsedate_to_datetime(retry) - now).total_seconds())
                except (TypeError, ValueError):
                    pass
    return max(60, min(24 * 3600, delay))


def _trim_cache(directory, keep):
    files = sorted(directory.glob('*.bin'), key=lambda p: p.stat().st_mtime, reverse=True)
    total = 0
    for i, path in enumerate(files):
        size = path.stat().st_size
        if path != keep and (i >= 8 or total + size > MAX_CACHE_BYTES):
            path.unlink(missing_ok=True)
        else:
            total += size


def _load(g, at, now, directory, allow_fetch, progress):
    directory.mkdir(parents=True, exist_ok=True)
    state_path, meta_path = directory / 'provider.json', directory / 'metadata.json'
    previous, meta = _read_json(state_path), _read_json(meta_path)
    can_fetch = allow_fetch and previous.get('nextAttempt', 0) <= now.timestamp()
    snapshot = None
    failure = None
    try:
        if not _valid_metadata(meta):
            meta = {}
        if can_fetch and (not meta or not 0 <= _age(meta, now) < TTL):
            meta = _fetch_metadata(now)
            _write_json(meta_path, meta)
        if not meta:
            return None, None, None, previous, 'No cached model geography; connect to load this area'
        region = _window(g, meta)
        if region is None:
            return None, meta, None, previous, 'Outside the NorKyst model domain'
        signature = _digest({'schema': SCHEMA, 'sourceSignature': meta['signature'], 'region': region})[:24]
        snapshot = _cached_snapshot(directory, meta, region, signature, now)
        bracket = _bracket(snapshot or {}, at, now)
        if can_fetch and (snapshot is None or not 0 <= _age(snapshot, now) < TTL or bracket is None):
            snapshot = _fetch_snapshot(meta, region, signature, now, progress)
            path = directory / f'{signature}-{int(now.timestamp() // TTL) * TTL}.bin'
            temp = path.with_suffix('.new')
            grid_store.write(temp, snapshot)
            temp.replace(path)
            _remember(directory, signature, snapshot)
            _trim_cache(directory, path)
            _write_json(state_path, {'failures': 0, 'nextAttempt': 0})
            previous = {}
        elif not can_fetch:
            failure = 'Provider retry is delayed' if allow_fetch else 'Using downloaded conditions only'
    except (OSError, ValueError, KeyError, OverflowError) as exc:
        failure = type(exc).__name__ + ': ' + str(exc)[:160]
        previous = {'failures': int(previous.get('failures', 0)) + 1,
                    'nextAttempt': now.timestamp() + _retry_delay(exc, now, previous),
                    'reason': failure}
        _write_json(state_path, previous)
    return snapshot, meta, locals().get('region'), previous, failure


def _sample(snapshot, bracket, index, name, deep=0):
    a, b, weight = bracket
    n = snapshot['region']['width'] * snapshot['region']['height']
    levels = 1 if name.startswith(('Uwind', 'Vwind')) else 2
    values = snapshot['fields'][name]
    return environment.blend(values[(a * levels + deep) * n + index],
                             values[(b * levels + deep) * n + index], weight)


def _physical(snapshot, bracket, index, lon, meta):
    val = lambda name, deep=0: _sample(snapshot, bracket, index, name, deep)
    t, sal = val('temperature'), val('salinity')
    u, v = val('u_eastward'), val('v_northward')
    uw, vw = val('Uwind_eastward'), val('Vwind_northward')
    t50, s50, u50, v50 = (val(name, 1) for name in ('temperature', 'salinity', 'u_eastward', 'v_northward'))
    result = {'temperature': t, 'salinity': sal, 'currentEast': u, 'currentNorth': v,
              'currentSpeed': math.hypot(u, v) if u is not None and v is not None else None,
              'temperature50m': t50, 'salinity50m': s50, 'currentEast50m': u50, 'currentNorth50m': v50,
              'thermalStratification': t - t50 if t is not None and t50 is not None else None,
              'salinityStratification': sal - s50 if sal is not None and s50 is not None else None,
              'currentShear': math.hypot(u-u50, v-v50)/50 if all(z is not None for z in (u,v,u50,v50)) else None,
              'windEast': uw, 'windNorth': vw,
              'windSpeed': math.hypot(uw, vw) if uw is not None and vw is not None else None,
              'windDirection': math.degrees(math.atan2(uw, vw)) % 360 if uw is not None and vw is not None else None,
              'environmentEstimated': snapshot['region']['stride'] > 1,
              'environmentSource': 'MET Norway NorKyst v3 numerical model'}
    width, height = snapshot['region']['width'], snapshot['region']['height']
    y, x = divmod(index, width)
    spacing = snapshot['region']['sampleSpacingM']
    # Decimation can skip land between samples. Derivatives are only calculated
    native = snapshot['region']['stride'] == 1
    neighbors = [yy*width+xx for yy,xx in ((y-1,x),(y+1,x),(y,x-1),(y,x+1))
                 if native and 0 <= yy < height and 0 <= xx < width]
    for name, output, current in (('temperature','temperatureFront',t), ('salinity','salinityFront',sal)):
        near = [_sample(snapshot, bracket, i, name) for i in neighbors]
        result[output] = max((abs(value-current)/(spacing/1000) for value in near
                              if value is not None and current is not None), default=None)
    result.update(convergence=None, vorticity=None, strain=None)
    if native and t is not None and 0 < y < height-1 and 0 < x < width-1:
        samples = [[_sample(snapshot, bracket, i, name) for i in
                    (index-1,index+1,index-width,index+width)] for name in ('u_eastward','v_northward')]
        if all(value is not None for row in samples for value in row) and all(
                _sample(snapshot,bracket,i,'temperature') is not None for i in
                (index-1,index+1,index-width,index+width)):
            angle = math.radians(lon - meta['projection']['straight_vertical_longitude_from_pole'])
            co, si = math.cos(angle), math.sin(angle)
            dux, duy = (samples[0][1]-samples[0][0])/(2*spacing), (samples[0][3]-samples[0][2])/(2*spacing)
            dvx, dvy = (samples[1][1]-samples[1][0])/(2*spacing), (samples[1][3]-samples[1][2])/(2*spacing)
            due, dun, dve, dvn = co*dux+si*duy, -si*dux+co*duy, co*dvx+si*dvy, -si*dvx+co*dvy
            result.update(convergence=-(due+dvn), vorticity=dve-dun, strain=math.hypot(due-dvn,dun+dve))
    earlier = (bracket[0]-1, bracket[1]-1, bracket[2])
    for name, output, current in (('temperature','temperatureChange3h',t), ('salinity','salinityChange3h',sal)):
        old = _sample(snapshot, earlier, index, name) if min(earlier[:2]) >= 0 else None
        result[output] = current-old if current is not None and old is not None else None
    old_u = _sample(snapshot,earlier,index,'u_eastward') if min(earlier[:2]) >= 0 else None
    old_v = _sample(snapshot,earlier,index,'v_northward') if min(earlier[:2]) >= 0 else None
    result['currentChange3h'] = math.hypot(u-old_u,v-old_v) if all(
        value is not None for value in (u,v,old_u,old_v)) else None
    return result


def _fill_connected(g, cells, direct, limit_km=12.):
    """Nearest complete donor by water-grid path, with unknown/land barriers."""
    wet = {(c[0],c[1]) for c in cells}
    complete = {key for key,value in direct.items() if all(value.get(name) is not None
                for name in ('temperature','salinity','currentEast','currentNorth'))}
    if not complete or len(complete) == len(wet):
        return direct, 0
    distances = {key:0. for key in complete}
    donors = {key:key for key in complete}
    queue = [(0.,*key) for key in complete]
    heapq.heapify(queue)
    while queue:
        distance,y,x = heapq.heappop(queue)
        if distance != distances[(y,x)]:
            continue
        lat = g['north']-(y+.5)*g['dy']
        for a,b in ((-1,0),(1,0),(0,-1),(0,1),(-1,-1),(-1,1),(1,-1),(1,1)):
            key = (y+a,x+b)
            if key not in wet or (a and b and ((y+a,x) not in wet or (y,x+b) not in wet)):
                continue
            step = math.hypot(a*g['dy']*111.2,b*g['dx']*111.2*math.cos(math.radians(lat)))
            next_distance = distance+step
            if next_distance <= limit_km and next_distance < distances.get(key,float('inf')):
                distances[key] = next_distance
                donors[key] = donors[(y,x)]
                heapq.heappush(queue,(next_distance,*key))
    output = dict(direct)
    count = 0
    for key,donor in donors.items():
        if key in complete:
            continue
        value = dict(direct[donor])
        existing = direct.get(key,{})
        for name in ('windEast','windNorth','windSpeed','windDirection'):
            if existing.get(name) is not None:
                value[name] = existing[name]
        for name in ('temperatureFront','salinityFront','convergence','vorticity','strain'):
            value[name] = None
        value.update(environmentEstimated=True, estimateDistanceKm=round(distances[key],3),
                     environmentEstimateMethod='Nearest model donor along connected terrain water')
        output[key] = value
        count += 1
    return output,count


def _mask(pack, name, g):
    try:
        raw = base64.b64decode(pack.get(name, ''), validate=True)
        return raw if len(raw)*8 >= g['height']*g['width'] else None
    except (ValueError, TypeError):
        return None


def _wet_bit(mask, index):
    return bool(mask[index // 8] & (1 << (7 - index % 8)))


def _wind_fetch(g, cell, direction, sea, valid):
    if sea is None or valid is None:
        return None
    lat, _ = _coordinate(g, cell)
    dy_m, dx_m = g['dy']*111200, g['dx']*111200*math.cos(math.radians(lat))
    step_m = max(250, min(dy_m, dx_m)/2)
    angle = math.radians(direction)
    for step in range(1, math.ceil(45000 / step_m)+1):
        distance = min(45000, step * step_m)
        y = round(cell[0] + math.cos(angle)*distance/dy_m)
        x = round(cell[1] - math.sin(angle)*distance/dx_m)
        if not (0 <= y < g['height'] and 0 <= x < g['width']):
            return None
        bit = y*g['width']+x
        if not _wet_bit(valid, bit):
            return None
        if not _wet_bit(sea, bit):
            return max(125, distance-step_m/2)
    return 45000.


def _wave(g, cell, physical, sea, valid):
    speed, direction = physical.get('windSpeed'), physical.get('windDirection')
    if speed is None or direction is None or not 0 < cell[2] < 12000:
        return None
    fetch = _wind_fetch(g, cell, direction, sea, valid)
    if fetch is None:
        return None
    u, depth = max(.1, speed), cell[2]
    nondim = 9.81*fetch/(u*u)
    dh = max(1e-6, math.tanh(.530*(9.81*depth/(u*u))**.75))
    dt = max(1e-6, math.tanh(.833*(9.81*depth/(u*u))**.375))
    height = .283*u*u/9.81*dh*math.tanh(.0125*nondim**.42/dh)
    period = max(.6, 7.54*u/9.81*dt*math.tanh(.077*nondim**.25/dt))
    result = wave_physics.physics(min(height,.6*depth),period,depth)
    result.update(waveEstimated=True, waveDirection=direction, fetchM=fetch,
                  waveSource='Local wind-fetch estimate; swell is not included')
    return result


def fields_for_pack(pack, at, now=None, allow_fetch=True, progress=None, cache_dir=None, include_waves=True):
    """Return cell-keyed model fields and explicit coverage/freshness provenance.

    Terrain rows are [row, column, depthM, ...]; row/column keys only identify this
    pack. Source fields always map through latitude/longitude and a signed region.
    No legacy habitat/environment caches or credentials are read or modified.
    """
    now, at = _utc(now or datetime.now(timezone.utc)), _utc(at)
    g = _pack_grid(pack)
    signature = _digest({'terrain': pack.get('gridSignature', pack.get('signature')),
                         'grid': g, 'schema': SCHEMA})
    total = len(pack.get('cells', []))
    status = {'state': 'unavailable', 'physicalSource': 'MET Norway NorKyst v3',
              'sourceUrl': SOURCE_URL, 'forecastAt': at.isoformat(), 'coveredSeaCells': 0,
              'totalSeaCells': total, 'waveSource': 'Local wind-fetch estimate; swell is not included',
              'waveEstimated': True, 'waveCells': 0, 'waveMissingCells': total, 'timeAvailable': False,
              'wavesRequested': include_waves,
              'scope': 'Numerical ocean/weather conditions, not whale observations'}
    output = {'cells': {}, 'gridSignature': pack.get('gridSignature', pack.get('signature', signature)),
              'environmentSignature': signature, 'status': status}
    if not total:
        status['reason'] = 'No known water cells in this terrain pack'
        return output
    if at.timestamp() > now.timestamp()+24*3600+60 or at.timestamp() < now.timestamp()-3600:
        status['reason'] = 'Regional forecast supports now through 24 hours ahead'
        return output
    progress = progress or (lambda *args: None)
    with _LOCK:
        snapshot, meta, region, retry, failure = _load(g, at, now, Path(cache_dir or DATA), allow_fetch, progress)
    status['reason'] = failure
    if retry.get('nextAttempt', 0) > now.timestamp():
        status['nextAttempt'] = retry['nextAttempt']
    if region is None:
        status['state'] = 'outside_coverage' if meta else 'unavailable'
        return output
    bracket = _bracket(snapshot or {}, at, now)
    if snapshot is None or bracket is None:
        status['reason'] = failure or 'Downloaded model does not cover the requested time'
        return output
    stale = _age(snapshot, now) >= TTL
    status.update(state='stale' if stale else 'available', freshness='stale' if stale else 'fresh', timeAvailable=True,
                  retrievedAt=snapshot['retrievedAt'], timeThrough=snapshot['times'][-1],
                  sourceSignature=snapshot['sourceSignature'], regionSignature=snapshot['regionSignature'],
                  sampleSpacingM=region['sampleSpacingM'], nativeResolutionM=800,
                  sourceGridShape=[region['height'],region['width']])
    sampled = {}
    for ci, cell in enumerate(pack['cells']):
        if ci % 1024 == 0:
            progress('environment',ci,total)
        row, col = cell[:2]
        if not (isinstance(row,int) and isinstance(col,int) and 0 <= row < g['height'] and 0 <= col < g['width']):
            continue
        lat, lon = _coordinate(g, cell)
        x, y = _source_position(lat,lon,meta)
        if not (0 <= x < meta['width'] and 0 <= y < meta['height']):
            continue
        xx, yy = round((x-region['x0'])/region['stride']), round((y-region['y0'])/region['stride'])
        if not (0 <= xx < region['width'] and 0 <= yy < region['height']):
            continue
        index = yy*region['width']+xx
        if index not in sampled:
            sampled[index] = _physical(snapshot,bracket,index,lon,meta)
        value = dict(sampled[index])
        if all(value.get(k) is None for k in ('temperature','currentSpeed','windSpeed')):
            continue
        value['environmentStale'] = stale
        output['cells'][(row,col)] = value
    direct_count = sum(value.get('temperature') is not None for value in output['cells'].values())
    output['cells'],estimated_count = _fill_connected(g,pack['cells'],output['cells'])
    sea, valid = _mask(pack,'seaMask',g), _mask(pack,'validMask',g)
    coverage = {name: 0 for name in dict.fromkeys(
        (*environment.SIMILARITY_SCALES, 'currentSpeed', 'temperature50m', 'salinity50m',
         'currentEast50m', 'currentNorth50m'))}
    for cell in pack['cells']:
        value = output['cells'].get((cell[0],cell[1]))
        if value is None:
            continue
        if include_waves:
            waves = _wave(g,cell,value,sea,valid)
            if waves:
                value.update(waves)
        for name in coverage:
            coverage[name] += value.get(name) is not None
    status.update(coveredSeaCells=coverage['temperature'], fieldCoverage=coverage,
                  directSeaCells=direct_count, estimatedSeaCells=estimated_count,
                  waveCells=coverage['waveHeight'], waveMissingCells=total-coverage['waveHeight'],
                  missingFields=[name for name,count in coverage.items() if count < total],
                  coverage='complete' if coverage['temperature']==total else 'partial')
    if not output['cells']:
        status.update(state='unavailable',reason='Model has no usable conditions at these water cells')
    progress('environment',total,total)
    return output
