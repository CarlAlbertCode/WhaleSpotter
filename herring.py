"""Dated catch evidence and conservative, sea-connected herring movement scenarios.

This estimates search support, not fish biomass, whale probability or bait-ball tracks.
Sources are listed in docs/data.md.
"""
import array
import calendar
import gzip
import hashlib
import json
import math
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).resolve().parent / 'data'
BASE = 'https://api.sildelaget.no/catchmap/MapService.svc/'
SOURCE = 'https://www.sildelaget.no/no/kart/'
_LOCK = threading.RLock()
_CACHE = {}


def read(name):
    try: return json.loads((DATA / name).read_text(encoding='utf-8'))
    except (OSError, ValueError): return {}


def write(name, value):
    path = DATA / name
    tmp = path.with_suffix(path.suffix + '.new')
    tmp.write_text(json.dumps(value, separators=(',', ':'), allow_nan=False), encoding='utf-8')
    tmp.replace(path)


@lru_cache(maxsize=1)
def areas():
    return read('herring_areas.json').get('areas', {})


def decode(raw):
    value = json.loads(raw)
    return json.loads(value) if isinstance(value, str) else value


def request(endpoint):
    """Conditional requests, bounded size and no retry loop on poor connections."""
    cache = read('herring_http_cache.json'); old = cache.get(endpoint, {})
    headers = {'User-Agent': 'WhaleSpotter/0.14', 'Accept': 'application/json', 'Accept-Encoding': 'gzip'}
    if old.get('etag'): headers['If-None-Match'] = old['etag']
    if old.get('modified'): headers['If-Modified-Since'] = old['modified']
    try:
        with urllib.request.urlopen(urllib.request.Request(BASE + endpoint, headers=headers), timeout=20) as response:
            raw = response.read(8_000_001)
            if len(raw) > 8_000_000: raise ValueError('Catch response exceeds size limit')
            if response.headers.get('Content-Encoding') == 'gzip':
                import io
                with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream: raw = stream.read(8_000_001)
            if len(raw) > 8_000_000: raise ValueError('Expanded catch response exceeds size limit')
            value = decode(raw)
            cache[endpoint] = {'etag': response.headers.get('ETag'), 'modified': response.headers.get('Last-Modified'), 'value': value}
            write('herring_http_cache.json', cache)
            return value
    except urllib.error.HTTPError as exc:
        if exc.code == 304 and 'value' in old: return old['value']
        raise


def reported_time(value):
    local = datetime.strptime(value, '%Y-%m-%d %H:%M')
    def last_sunday(month):
        day = calendar.monthrange(local.year, month)[1]
        return day - (datetime(local.year, month, day).weekday() + 1) % 7
    summer = datetime(local.year, 3, last_sunday(3), 3) <= local < datetime(local.year, 10, last_sunday(10), 2)
    return (local - timedelta(hours=2 if summer else 1)).replace(tzinfo=timezone.utc)


def normalize(rows, code, now):
    if not isinstance(rows, list): raise ValueError('Unexpected catch-detail response')
    grouped = {}; seen = set(); excluded = 0
    for row in rows:
        if not isinstance(row, dict): continue
        if str(row.get('Species', '')).upper() != 'NVG-SILD': continue
        if str(row.get('Type', '')).upper() != 'DIREKTE': excluded += 1; continue
        if row.get('Rute') != code: continue
        try:
            when = reported_time(row['RegistrationDate']); tons = float(row['WeightInTons'])
            if not 0 <= (now-when).total_seconds() <= 14*86400 or not math.isfinite(tons) or tons <= 0: continue
        except (ValueError, TypeError, KeyError): continue
        signature = json.dumps(row, sort_keys=True, ensure_ascii=True)
        if signature in seen: continue
        seen.add(signature)
        vessel = str(row.get('BoatName', '')).strip()
        identity = (code, when.isoformat(), vessel, str(row.get('AuctionNumber', '')))
        key = hashlib.sha256('|'.join(identity).encode()).hexdigest()[:24]
        if key not in grouped:
            grouped[key] = {'id': key, 'area': code, 'reportedAt': when.isoformat(), 'firstSeenAt': now.isoformat(),
                            'vessel': vessel, 'tonnes': 0., 'species': 'NVG-sild', 'locationType': 'reporting area',
                            'catchTimeKnown': False, 'source': SOURCE}
        grouped[key]['tonnes'] += tons
    return list(grouped.values()), excluded


def archive(records, now, refreshed=()):
    with sqlite3.connect(DATA/'herring_history.sqlite3') as con:
        con.execute('CREATE TABLE IF NOT EXISTS catches(id TEXT PRIMARY KEY, first_seen TEXT, reported_at TEXT, payload TEXT)')
        present={row['id'] for row in records}
        for identity,raw in con.execute('SELECT id,payload FROM catches WHERE reported_at>=?',((now-timedelta(days=7)).isoformat(),)).fetchall():
            prior=json.loads(raw)
            if prior['area'] in refreshed and identity not in present:
                prior['supersededAt']=now.isoformat()
                con.execute('UPDATE catches SET payload=? WHERE id=?',(json.dumps(prior),identity))
        for row in records:
            prior = con.execute('SELECT first_seen FROM catches WHERE id=?', (row['id'],)).fetchone()
            if prior: row['firstSeenAt'] = prior[0]
            con.execute('INSERT OR REPLACE INTO catches VALUES(?,?,?,?)', (row['id'], row['firstSeenAt'], row['reportedAt'], json.dumps(row)))
        con.execute('DELETE FROM catches WHERE reported_at<?', ((now-timedelta(days=730)).isoformat(),))
        recent=[json.loads(r[0]) for r in con.execute('SELECT payload FROM catches WHERE reported_at>=?', ((now-timedelta(days=14)).isoformat(),))]
        return [r for r in recent if not r.get('supersededAt')]


def fetch(now):
    if not areas():
        from build_herring_areas import build
        geometry = build(request('CatchAreas'), DATA)
        if not geometry['areas']:
            raise ValueError('No catch areas available')
        write('herring_areas.json', geometry)
        areas.cache_clear()
    figures = request('CatchFigures/7D/nb-NO')
    if not isinstance(figures, dict): raise ValueError('Unexpected catch-area response')
    previous = read('herring_latest.json'); checks = previous.get('areaChecks', {})
    codes = [code for code, item in figures.items() if code in areas() and
             any(str(d.get('SpeciesCode', '')).upper() == 'NVG-SILD' and d.get('Volume', 0) > 0 for d in item.get('Details', []))]
    selected = sorted(codes, key=lambda c: checks.get(c, ''))[:6]
    records = list(previous.get('records', [])); excluded = 0
    for code in selected:
        time.sleep(1)
        rows, omitted = normalize(request('CatchDetails/' + code.lstrip('#') + '/7D/nb-NO'), code, now)
        records = [r for r in records if r['area'] != code or r['reportedAt'] < (now-timedelta(days=7)).isoformat()] + rows
        excluded += omitted; checks[code] = now.isoformat()
    records = archive(records, now, selected)
    result = {'retrievedAt': now.isoformat(), 'source': SOURCE, 'providerWindowDays': 7, 'retainedDays': 14,
              'records': records, 'areaChecks': checks, 'excludedPenRows': excluded,
              'partial': len(selected) < len(codes), 'locationPrecision': 'reporting area; no exact catch position or catch time'}
    write('herring_latest.json', result)
    return {'status': 'partial' if result['partial'] else 'available', 'retrievedAt': now.isoformat(), 'records': len(records)}


def active_records(now, snap=None):
    snap = snap if snap is not None else read('herring_latest.json')
    rows = []
    for r in snap.get('records', []):
        try:
            age = (now-datetime.fromisoformat(r['reportedAt'])).total_seconds()/3600
            known = datetime.fromisoformat(r['firstSeenAt']) <= now
            if r.get('supersededAt') and datetime.fromisoformat(r['supersededAt'])<=now: continue
            if known and 0 <= age <= 336 and r['area'] in areas(): rows.append((r, age))
        except (KeyError, ValueError, TypeError): continue
    return rows


def summary(now):
    snap = read('herring_latest.json'); rows = active_records(now, snap)
    local = [(r, age) for r, age in rows if areas()[r['area']]['seaCells']]
    return {'source': SOURCE, 'retrievedAt': snap.get('retrievedAt'), 'localReports': len(local),
            'outsideRangeReports': len(rows)-len(local), 'outsideReportsUsed': sum(not areas()[r['area']]['seaCells'] and areas()[r['area']].get('movementSeaCells',0)>0 for r,age in rows), 'localTonnes': round(sum(r['tonnes'] for r, _ in local), 1),
            'latestReportedAt': max((r['reportedAt'] for r, _ in local), default=None),
            'excludedPenRows': snap.get('excludedPenRows', 0), 'partial': snap.get('partial', False),
            'locationPrecision': 'reporting area', 'catchTimeKnown': False, 'validatedMovement': False,
            'scenarios': 3, 'movementGridMetres': 1800, 'outsideBufferKm': 75, 'outsideCurrentSpacingM': 3200, 'depthCoverageM': [0, 50], 'sourceWindowDays': 7, 'historyDays': 14,
            'method': 'winter retention / active movement with surface and 50 m currents; coast constrained',
            'missing': ['live sonar schools', 'live prey biomass', 'deep winter currents below 50 m', 'live oxygen']}


def make_graph(cells, coordinate, split_range=False, grid=None):
    """Merge connected 4x4 water cells only. Islands and narrow channels retain their edges."""
    dy,dx=(grid['dy'],grid['dx']) if grid else (.004,.012)
    lookup = {(c[0], c[1]): c for c in cells}; remaining = set(lookup); index = {}; nodes = []
    for start in sorted(lookup):
        if start not in remaining: continue
        stack = [start]; remaining.remove(start); members = []
        while stack:
            key = stack.pop(); members.append(key); y, x = key
            for other in ((y-1, x), (y+1, x), (y, x-1), (y, x+1)):
                if other in remaining and (other[0]//4, other[1]//4) == (start[0]//4, start[1]//4) and (not split_range or lookup[other][4]==lookup[start][4]):
                    remaining.remove(other); stack.append(other)
        coords = [coordinate(lookup[k]) for k in members]
        n = len(nodes)
        for k in members: index[k] = n
        nodes.append({'keys': members, 'lat': sum(v[0] for v in coords)/len(coords),
                      'lon': sum(v[1] for v in coords)/len(coords), 'depth': sum(lookup[k][2] for k in members)/len(members), 'edges': [], 'edgeWidths': {},
                      'area': len(members)*dy*111200*dx*111200*math.cos(math.radians(sum(v[0] for v in coords)/len(coords))),
                      'insideTour': bool(lookup[start][4]) if split_range else True,
                      'rangeEdge': any(lookup[k][5] for k in members) if split_range else False})
    linked = {};normals={}
    for (y, x), i in index.items():
        for k in ((y+1, x), (y, x+1)):
            j = index.get(k)
            if j is not None and j != i:
                pair=tuple(sorted((i,j)))
                face=dy*111200 if k[1]!=x else dx*111200*math.cos(math.radians(nodes[i]['lat']))
                linked[pair]=linked.get(pair,0.)+face
                direction=1 if i==pair[0] else -1
                ex,ny=normals.get(pair,(0.,0.))
                normals[pair]=(ex+(direction*face if k[1]!=x else 0.),ny+(-direction*face if k[0]!=y else 0.))
    for i, j in sorted(linked):
        a, b = nodes[i], nodes[j]
        east = (b['lon']-a['lon'])*111200*math.cos(math.radians(a['lat'])); north = (b['lat']-a['lat'])*111200
        distance = max(200, math.hypot(east, north))
        ex,ny=(v/linked[(i,j)] for v in normals[(i,j)])
        a['edges'].append((j,ex,ny,distance)); b['edges'].append((i,-ex,-ny,distance))
        a['edgeWidths'][j]=b['edgeWidths'][i]=linked[(i,j)]
    return nodes, index


@lru_cache(maxsize=1)
def movement_grid():
    with gzip.open(DATA/'herring_grid.bin','rt') as f:return json.load(f)


@lru_cache(maxsize=1)
def graph():
    import habitat
    return make_graph(movement_grid()['cells'], habitat.coordinate, split_range=True)


def phase(at):
    if at.month in (10, 11, 12): return 'winter'
    if at.month in (1, 2, 3): return 'spawning'
    return 'feeding'


def velocity(node, values, at, scenario):
    import environment_learning
    light = max(0., min(1., (environment_learning.solar_elevation(node['lat'], node['lon'], at)+6)/12))
    deep = min(1., max(0., (.25, .60, .90)[scenario] + .15*light))
    u, v = values.get('currentEast'), values.get('currentNorth')
    if u is None or v is None: return 0., 0.
    u50, v50 = values.get('currentEast50m'), values.get('currentNorth50m')
    if u50 is not None and v50 is not None: u, v = u*(1-deep)+u50*deep, v*(1-deep)+v50*deep
    coupling = (.2, .45, .7)[scenario]
    return max(-1., min(1., u))*coupling, max(-1., min(1., v))*coupling


def transition_rates(nodes, fields, at, scenario):
    env = [next((fields[k] for k in n['keys'] if fields.get(k)), {}) for n in nodes]
    speeds = [velocity(n, v, at, scenario) for n, v in zip(nodes, env)]
    stage = phase(at); rates = []
    for i, n in enumerate(nodes):
        values = env[i]; u, v = speeds[i]; choices = []; benefits = []
        t = values.get('temperature50m')
        if t is None: t = values.get('temperature')
        for j, ex, ny, distance in n['edges']:
            other = env[j]; temp = other.get('temperature50m')
            if temp is None: temp = other.get('temperature')
            benefit = .35*max(-1., min(1., (math.hypot(u, v)-math.hypot(*speeds[j]))/.3))
            benefit += .4*(min(1., nodes[j]['depth']/50)-min(1., n['depth']/50))
            if t is not None and temp is not None and min(t, temp) < 2:
                benefit += .3*max(-1., min(1., temp-t))
            if stage == 'spawning':
                benefit += -.5*ny/(1+abs(nodes[j]['depth']-n['depth'])/100)
            elif stage == 'feeding':
                a, b = values.get('temperatureFront'), other.get('temperatureFront')
                if a is not None and b is not None: benefit += .15*max(-1., min(1., (b-a)/.3))
            benefits.append(max(0., benefit)); choices.append((j, ex, ny, distance))
        total = sum(benefits); swim = .10 if stage == 'winter' else .25
        row = []
        for (j, ex, ny, distance), benefit in zip(choices, benefits):
            missing = not values or values.get('environmentEstimated', False)
            mixing = (.035, .065, .10)[scenario] * (1.5 if missing else 1.)
            drift = max(0., u*ex+v*ny)
            active = swim*benefit/total if total else 0.
            width=n.get('edgeWidths',{}).get(j,450.)
            area=n.get('area',len(n['keys'])*450.*450.)
            # Shared-face flux / water area: uniform density remains uniform under diffusion,
            # including narrow cells near the coast. Mixing speed converts to diffusivity.
            row.append((j, (drift+active+mixing*900/distance)*width/area))
        if n.get('rangeEdge'): row.append((-1, (math.hypot(u,v)+.04)/1800))
        rates.append(row)
    return rates


def transport_plan(rates, seconds):
    largest = max((sum(v for _, v in row) for row in rates), default=0.)
    steps = max(1, math.ceil(seconds*largest/.75)); dt = seconds/steps
    edges = [[(j, rate*dt) for j, rate in row] for row in rates]
    retained = [1-sum(v for _, v in row) for row in edges]
    return steps,edges,retained


def transport(mass, rates, seconds, plan=None):
    """Nonnegative conservative graph flux; adaptive step satisfies the outgoing CFL bound."""
    if not any(mass): return mass[:]
    steps,edges,retained=plan or transport_plan(rates,seconds)
    for _ in range(steps):
        out = [mass[i]*retained[i] for i in range(len(mass))]
        for i, amount in enumerate(mass):
            if amount:
                for j, share in edges[i]:
                    if j >= 0: out[j] += amount*share
        mass = out
    return mass


def initial(now, species):
    import habitat, fishing_activity
    nodes, index = graph(); seasonal = []; catches = [0.]*len(nodes); incoming = [0.]*len(nodes)
    for n in nodes:
        seasonal.append(habitat.science_score(n['lat'], n['lon'], now, species, now)[0]/100*len(n['keys']))
    per_area = {}; recent_age = {}
    for r, age in active_records(now):
        area=areas()[r['area']]
        if not area.get('movementSeaCells',area['seaCells']): continue
        key = (r['vessel'], r['reportedAt'][:10])
        value = 2**(-(age+12)/48)
        bucket = per_area.setdefault(r['area'], {})
        bucket[key] = max(bucket.get(key, 0.), value)
        recent_age[r['area']] = min(recent_age.get(r['area'], 999.), age)
    ages = {}; effort=fishing_activity.support(now)
    for code, days in per_area.items():
        strength = .65*(1-math.exp(-sum(days.values())/2))
        area=areas()[code]
        for y, first, last in area.get('movementSpans',area['spans']):
            for x in range(first, last+1):
                i = index.get((y, x))
                if i is not None:
                    lat,lon=habitat.coordinate([y,x]); f=effort.get((round(lat*100),round(lon*100)),0.)
                    value=strength*(1+.12*f)
                    catches[i] += value
                    if not nodes[i].get('insideTour',True):incoming[i]+=value
                    ages[i] = min(ages.get(i, 999.), recent_age[code])
    for i,n in enumerate(nodes):
        cell_area=n.get('area',len(n['keys'])*450.*450.)/len(n['keys'])
        seasonal[i]*=cell_area; catches[i]*=cell_area;incoming[i]*=cell_area
    return seasonal, catches, ages, incoming


def forecast(now, horizon=0, species='both', progress=None):
    progress=progress or (lambda *args:None)
    import environment, herring_environment
    horizon = max(0., min(24., float(horizon)))
    revisions = tuple((DATA/n).stat().st_mtime_ns if (DATA/n).exists() else 0 for n in ('herring_latest.json', 'environment_latest.bin', 'herring_environment.bin', 'gfw_latest.json', 'gfw_settings.json'))
    key = (int(now.timestamp()//10800), revisions, species)
    with _LOCK:
        if key not in _CACHE:
            _CACHE.clear()
            seasonal, catch, ages, incoming = initial(now, species)
            _CACHE[key] = {'at': now, 'states': {0: [(array.array('f',seasonal), array.array('f',catch), array.array('f',incoming)) for _ in range(3)]}, 'ages': ages, 'peaks': [max((v/nodes.get('area',len(nodes['keys'])*450.*450.) for v,nodes in zip(values,graph()[0])),default=0.) for values in (seasonal,catch)]}
        cached = _CACHE[key]; nodes, index = graph(); end = math.ceil(horizon)
        for hour in range(max(cached['states'])+1, end+1):
            progress('prey',hour-1,max(1,end))
            block = (hour-1)//3
            if cached.get('rateBlock') != block:
                at = cached['at']+timedelta(hours=block*3+1.5)
                fields = herring_environment.fields(at, now)
                fields.update(environment.water_fields(at, now))
                cached['rates'] = [transition_rates(nodes, fields, at, s) for s in range(3)]
                cached['plans']=[transport_plan(rates,3600) for rates in cached['rates']]
                cached['rateBlock'] = block
            states = []
            for scenario, traces in enumerate(cached['states'][hour-1]):
                rates = cached['rates'][scenario]
                states.append(tuple(array.array('f',transport(trace,rates,3600,cached['plans'][scenario])) for trace in traces))
            cached['states'][hour] = states
            progress('prey',hour,max(1,end))
        left = math.floor(horizon); mix = horizon-left; rows = {}
        for i, n in enumerate(nodes):
            scale = n.get('area',len(n['keys'])*450.*450.); seasons = []; catches = []; incoming=[]
            for scenario in range(3):
                a, b = cached['states'][left][scenario], cached['states'][end][scenario]
                seasons.append(min(cached['peaks'][0],(a[0][i]*(1-mix)+b[0][i]*mix)/scale))
                rawcatch=(a[1][i]*(1-mix)+b[1][i]*mix)/scale
                limited=min(cached['peaks'][1],rawcatch)
                catches.append(limited)
                incoming.append(min(limited,(a[2][i]*(1-mix)+b[2][i]*mix)/scale*(limited/rawcatch if rawcatch else 0.)))
            sea = min(1., sum(seasons)/3); catch = min(1., sum(catches)/3)*2**(-horizon/48)
            spread = min(1., max(max(seasons)-min(seasons), max(catches)-min(catches))) if horizon else 0.
            if n.get('insideTour',True):
                for k in n['keys']: rows[k] = (sea, catch, spread, cached['ages'].get(i),min(catch,sum(incoming)/3*2**(-horizon/48)))
        return rows


def features(value):
    if value is None: return {}
    sea, catch, spread, age, incoming = value
    return {'herringSeasonalSupport': sea, 'herringCatchSupport': catch,
            'herringMovementSpread': spread, 'herringCatchAgeHours': age, 'herringIncomingSupport': incoming}
