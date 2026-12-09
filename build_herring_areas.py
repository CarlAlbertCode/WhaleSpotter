"""Map public Sildelaget reporting polygons onto the existing sea grid (build time)."""
import gzip
import json
import urllib.request
from datetime import datetime, timezone
import habitat

SOURCE = 'https://api.sildelaget.no/catchmap/MapService.svc/CatchAreas'


def inside(lat, lon, polygon):
    result = False
    for (ay, ax), (by, bx) in zip(polygon, polygon[1:]+polygon[:1]):
        if (ay > lat) != (by > lat) and lon < (bx-ax)*(lat-ay)/(by-ay)+ax:
            result = not result
    return result


def build(raw, data_dir=habitat.DATA):
    with gzip.open(data_dir / 'herring_grid.bin', 'rt') as f: movement = json.load(f)['cells']
    coords = [(c, *habitat.coordinate(c)) for c in movement]
    local = habitat.cells_by_key()
    areas = {}
    for code, area in raw.items():
        polygon = [[v['Latitude'], v['Longitude']] for v in area['Coordinates']]
        if len(polygon) < 3: continue
        south, north = min(v[0] for v in polygon), max(v[0] for v in polygon)
        west, east = min(v[1] for v in polygon), max(v[1] for v in polygon)
        if north < 69 or south > 71.2 or east < 16 or west > 24.5: continue
        rows = {}
        for c, lat, lon in coords:
            if south <= lat <= north and west <= lon <= east and inside(lat,lon,polygon):
                rows.setdefault(c[0],[]).append(c[1])
        spans = []
        for y, xs in sorted(rows.items()):
            xs.sort(); start = last = xs[0]
            for x in xs[1:]:
                if x > last+1: spans.append([y,start,last]); start = x
                last = x
            spans.append([y,start,last])
        areas[code] = {'polygon':polygon,'bounds':[south,west,north,east],
                       'movementSpans':spans,'movementSeaCells':sum(len(xs) for xs in rows.values()),
                       'spans':[[y,x,x] for y,xs in rows.items() for x in xs if (y,x) in local],
                       'seaCells':sum((y,x) in local for y,xs in rows.items() for x in xs)}
    return {'source':SOURCE,'retrievedAt':datetime.now(timezone.utc).isoformat(),
            'grid':{k:habitat.grid()[k] for k in ('north','west','dy','dx','height','width')},'areas':areas}


if __name__ == '__main__':
    request = urllib.request.Request(SOURCE,headers={'User-Agent':'WhaleSpotter area-grid build'})
    with urllib.request.urlopen(request,timeout=30) as response: raw = json.load(response)
    if isinstance(raw,str): raw = json.loads(raw)
    (habitat.DATA / 'herring_areas.json').write_text(json.dumps(build(raw),separators=(',',':')))
