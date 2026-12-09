"""Bounded, on-demand EMODnet terrain packs. Android runtime uses only stdlib."""
import array
import base64
import gzip
import hashlib
import json
import math
import os
import struct
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

SOURCE = 'https://ows.emodnet-bathymetry.eu/wcs'
SOURCE_URL = 'https://emodnet.ec.europa.eu/en/bathymetry'
USER_AGENT = 'WhaleSpotter/3.0 (+https://github.com/CarlAlbertCode/WhaleSpotter)'
DATA = Path(__file__).resolve().parent / 'data' / 'norway_terrain'
COVERAGE = (-36., 15., 43., 89.)
MAX_DIM = 320
MAX_CELLS = 65000
MAX_RESPONSE = 8 * 1024 * 1024
MAX_REQUESTS = 32
MAGIC = b'WSTERRAIN2\n'
FIELDS = ['row', 'column', 'depthM', 'slopeMPerKm', 'reliefM', 'seaFraction']


def _utc(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def _bounds(value):
    if isinstance(value, dict):
        value = [value[k] for k in ('west', 'south', 'east', 'north')]
    if len(value) != 4:
        raise ValueError('Terrain bounds must be west, south, east, north')
    west, south, east, north = map(float, value)
    if not all(map(math.isfinite, (west, south, east, north))):
        raise ValueError('Terrain bounds must be finite')
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        raise ValueError('Invalid terrain bounds')
    return west, south, east, north


def grid_for_bounds(bounds, spacing_m=800):
    """Quantize a region and increase spacing until its full grid is bounded."""
    requested = _bounds(bounds)
    west, south = max(requested[0], COVERAGE[0]), max(requested[1], COVERAGE[1])
    east, north = min(requested[2], COVERAGE[2]), min(requested[3], COVERAGE[3])
    if west >= east or south >= north:
        return None
    spacing = 800. if spacing_m is None else float(spacing_m)
    if not math.isfinite(spacing) or spacing <= 0:
        raise ValueError('Terrain spacing must be positive')
    spacing = 200 * 2 ** max(0, math.ceil(math.log2(spacing / 200)))
    latitude_band = min(85, max(15, round((south + north) / 10) * 5))
    for _ in range(20):
        dy = spacing / 111200
        dx = dy / math.cos(math.radians(latitude_band))
        left = math.floor(west / dx / 8) * 8
        right = math.ceil(east / dx / 8) * 8
        bottom = math.floor(south / dy / 8) * 8
        top = math.ceil(north / dy / 8) * 8
        width, height = right - left, top - bottom
        if width <= MAX_DIM and height <= MAX_DIM and width * height <= MAX_CELLS:
            grid = {'north': top * dy, 'west': left * dx, 'dx': dx, 'dy': dy,
                    'width': width, 'height': height}
            return _spec(grid, spacing)
        spacing *= 2
    raise ValueError('Terrain region cannot fit the grid budget')


def _spec(grid, spacing):
    identity = {'schema': 2, 'source': 'emodnet:mean', 'grid': grid}
    signature = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return {'grid': grid, 'gridSignature': signature, 'sampleSpacingM': spacing,
            'bounds': [grid['west'], grid['north'] - grid['height'] * grid['dy'],
                       grid['west'] + grid['width'] * grid['dx'], grid['north']]}


def _parts(spec):
    grid = spec['grid']
    width = min(grid['width'], max(1, math.floor(3. / grid['dx'])))
    height = min(grid['height'], max(1, math.floor(2. / grid['dy'])))
    parts = []
    for row in range(0, grid['height'], height):
        for col in range(0, grid['width'], width):
            child = dict(grid, north=grid['north'] - row * grid['dy'], west=grid['west'] + col * grid['dx'],
                         width=min(width, grid['width'] - col), height=min(height, grid['height'] - row))
            parts.append((row, col, _spec(child, spec['sampleSpacingM'])))
    return parts


def _tiff_tags(blob):
    if len(blob) < 8 or len(blob) > MAX_RESPONSE or blob[:2] not in (b'II', b'MM'):
        raise ValueError('Terrain provider did not return a bounded TIFF')
    order = '<' if blob[:2] == b'II' else '>'
    if struct.unpack_from(order + 'H', blob, 2)[0] != 42:
        raise ValueError('Unsupported terrain TIFF version')
    offset = struct.unpack_from(order + 'I', blob, 4)[0]
    if not 8 <= offset <= len(blob) - 2:
        raise ValueError('Invalid TIFF directory')
    count = struct.unpack_from(order + 'H', blob, offset)[0]
    if count > 64 or offset + 2 + count * 12 + 4 > len(blob):
        raise ValueError('Invalid TIFF directory length')
    formats = {1: 'B', 2: 'c', 3: 'H', 4: 'I', 5: 'II', 6: 'b', 7: 'B',
               8: 'h', 9: 'i', 10: 'ii', 11: 'f', 12: 'd'}
    tags = {}
    for i in range(count):
        start = offset + 2 + i * 12
        tag, kind, length = struct.unpack_from(order + 'HHI', blob, start)
        if kind not in formats or length > 8192 or tag in tags:
            raise ValueError('Unsupported or duplicate TIFF field')
        fmt = formats[kind]
        size = struct.calcsize(order + fmt) * length
        address = start + 8 if size <= 4 else struct.unpack_from(order + 'I', blob, start + 8)[0]
        if address + size > len(blob):
            raise ValueError('Truncated TIFF field')
        if kind == 2:
            tags[tag] = blob[address:address + size].rstrip(b'\0').decode('ascii', errors='strict')
        else:
            tags[tag] = struct.unpack_from(order + fmt * length, blob, address)
    return order, tags


def decode_geotiff(blob, expected_grid, *, source_grid=False):
    """Decode the provider's uncompressed, single-band Float32 classic GeoTIFF."""
    order, tags = _tiff_tags(blob)
    def first(tag, default=None):
        value = tags.get(tag)
        return value[0] if value else default
    width, height = first(256), first(257)
    if (not isinstance(width, int) or not isinstance(height, int) or
            not 1 <= width <= MAX_DIM or not 1 <= height <= MAX_DIM or width * height > MAX_CELLS):
        raise ValueError('Terrain TIFF dimensions exceed the budget')
    if any(first(tag, default) != required for tag, default, required in
           [(258, None, 32), (259, 1, 1), (277, 1, 1), (284, 1, 1),
            (339, 1, 3), (274, 1, 1), (317, 1, 1)]):
        raise ValueError('Unsupported terrain TIFF pixel encoding')
    keys = tags.get(34735, ())
    if len(keys) < 4 or keys[0] != 1 or len(keys) != 4 + keys[3] * 4:
        raise ValueError('Missing terrain coordinate reference')
    references = {keys[i]: keys[i + 3] for i in range(4, len(keys), 4)
                  if keys[i + 1] == 0 and keys[i + 2] == 1}
    if references.get(2048) != 4326 or references.get(1025, 1) != 1:
        raise ValueError('Unsupported terrain coordinate reference')
    transform = tags.get(34264)
    if transform:
        if len(transform) != 16 or any(abs(transform[i]) > 1e-12 for i in (1, 2, 4, 6)):
            raise ValueError('Rotated terrain TIFF is unsupported')
        west, north, dx, dy = transform[3], transform[7], transform[0], -transform[5]
    else:
        scale, tie = tags.get(33550, ()), tags.get(33922, ())
        if len(scale) != 3 or len(tie) != 6:
            raise ValueError('Missing terrain geotransform')
        dx, dy = scale[:2]
        west, north = tie[3] - tie[0] * dx, tie[4] + tie[1] * dy
    actual = {'width': width, 'height': height, 'west': west, 'north': north, 'dx': dx, 'dy': dy}
    if dx <= 0 or dy <= 0 or not all(math.isfinite(v) for v in (west, north, dx, dy)):
        raise ValueError('Invalid terrain geotransform')
    if width != expected_grid['width'] or height != expected_grid['height']:
        raise ValueError('Terrain TIFF does not match the requested dimensions')
    if source_grid:
        east = west + width * dx
        south = north - height * dy
        expected_east = expected_grid['west'] + width * expected_grid['dx']
        expected_south = expected_grid['north'] - height * expected_grid['dy']
        # WCS snaps the bounds before scaling. Align the returned pixels by their coordinates.
        lon_margin = max(.003, .5 * expected_grid['dx'])
        lat_margin = max(.003, .5 * expected_grid['dy'])
        if (max(abs(west - expected_grid['west']), abs(east - expected_east)) > lon_margin
                or max(abs(north - expected_grid['north']), abs(south - expected_south)) > lat_margin):
            raise ValueError('Terrain TIFF is outside the requested region')
    elif any(abs(actual[k] - expected_grid[k]) > 1e-7 for k in ('west', 'north', 'dx', 'dy')):
        raise ValueError('Terrain TIFF does not match the requested grid')
    if 324 in tags:
        block_width, block_height = first(322), first(323)
        offsets, lengths = tags.get(324, ()), tags.get(325, ())
    else:
        block_width, block_height = width, min(height, first(278, height))
        offsets, lengths = tags.get(273, ()), tags.get(279, ())
    if not block_width or not block_height or not 1 <= block_width <= 1024 or not 1 <= block_height <= 1024:
        raise ValueError('Invalid terrain TIFF block geometry')
    across = math.ceil(width / block_width)
    total = across * math.ceil(height / block_height)
    if len(offsets) != total or len(lengths) != total:
        raise ValueError('Incomplete terrain TIFF blocks')
    values = array.array('f', [float('nan')]) * (width * height)
    for block, (offset, length) in enumerate(zip(offsets, lengths)):
        x, y = block % across * block_width, block // across * block_height
        rows, columns = min(block_height, height - y), min(block_width, width - x)
        required = ((rows - 1) * block_width + columns) * 4
        if offset < 8 or length < required or length > 4 * 1024 * 1024 or offset + length > len(blob):
            raise ValueError('Truncated terrain TIFF block')
        for row in range(rows):
            samples = struct.unpack_from(order + str(columns) + 'f', blob, offset + row * block_width * 4)
            values[(y + row) * width + x:(y + row) * width + x + columns] = array.array('f', samples)
    nodata = tags.get(42113)
    try:
        nodata = float(nodata) if nodata is not None else None
    except ValueError:
        raise ValueError('Invalid terrain no-data value') from None
    for i, value in enumerate(values):
        lat = north - (i // width + .5) * dy
        lon = west + (i % width + .5) * dx
        if (not math.isfinite(value) or not -12000 <= value <= 9000 or value == nodata or
                not COVERAGE[0] <= lon <= COVERAGE[2] or not COVERAGE[1] <= lat <= COVERAGE[3]):
            values[i] = float('nan')
    if not source_grid:
        return values
    cols = [math.floor((expected_grid['west'] + (i + .5) * expected_grid['dx'] - west) / dx)
            for i in range(width)]
    rows = [math.floor((north - expected_grid['north'] + (i + .5) * expected_grid['dy']) / dy)
            for i in range(height)]
    return array.array('f', (values[row * width + col] if 0 <= row < height and 0 <= col < width
                            else float('nan') for row in rows for col in cols))


def _little_bytes(values):
    result = array.array('f', values)
    if sys.byteorder != 'little':
        result.byteswap()
    return result.tobytes()


def _result(spec, values=None, status='unavailable', reason=None, retrieved_at=None, **extra):
    grid = spec['grid']
    result = dict(spec, signature=spec['gridSignature'], status=status, reason=reason,
                  source={'name': 'EMODnet Bathymetry mean depth', 'url': SOURCE_URL,
                          'service': SOURCE, 'nativeResolutionDegrees': 1 / 960,
                          'scope': 'gridded seabed model; not for navigation'},
                  retrievedAt=retrieved_at, cellFields=list(FIELDS), cells=[],
                  seaMask='', validMask='', maskBitOrder='MSB-first',
                  descriptorCompatible=spec['sampleSpacingM'] <= 900,
                  descriptorScale={'reliefRadiusKm': 1.8, 'seaFractionRadiusKm': 3.15,
                                   'approximate': True, 'sampleSpacingM': spec['sampleSpacingM']}, **extra)
    if values is None:
        result['coverage'] = {'wetCells': 0, 'landCells': 0, 'missingCells': grid['width'] * grid['height']}
        result['coverageStatus'] = 'missing'
        return result
    width, height = grid['width'], grid['height']
    valid = bytearray(math.isfinite(v) for v in values)
    sea = bytearray(known and v < 0 for known, v in zip(valid, values))
    def packed(mask):
        bits = bytearray((len(mask) + 7) // 8)
        for i, value in enumerate(mask):
            if value:
                bits[i // 8] |= 1 << (7 - i % 8)
        return base64.b64encode(bits).decode('ascii')
    result.update(seaMask=packed(sea), validMask=packed(valid))
    result['terrainSignature'] = hashlib.sha256(spec['gridSignature'].encode() + _little_bytes(values)).hexdigest()
    stride = width + 1
    def prefix(mask):
        sums = array.array('I', [0]) * (stride * (height + 1))
        for row in range(height):
            total = 0
            for col in range(width):
                total += mask[row * width + col]
                sums[(row + 1) * stride + col + 1] = sums[row * stride + col + 1] + total
        return sums
    valid_sum, sea_sum = prefix(valid), prefix(sea)
    def count(sums, top, left, bottom, right):
        return sums[bottom * stride + right] - sums[top * stride + right] - sums[bottom * stride + left] + sums[top * stride + left]
    def known_box(row, col, ry, rx):
        top, left, bottom, right = row - ry, col - rx, row + ry + 1, col + rx + 1
        if top < 0 or left < 0 or bottom > height or right > width:
            return None
        if count(valid_sum, top, left, bottom, right) != (bottom - top) * (right - left):
            return None
        return top, left, bottom, right
    cells = result['cells']
    for i, wet in enumerate(sea):
        if not wet:
            continue
        row, col = divmod(i, width)
        depth = -values[i]
        horizontal = grid['dx'] * 111.2 * math.cos(math.radians(grid['north'] - (row + .5) * grid['dy']))
        vertical = grid['dy'] * 111.2
        slopes = []
        slope_known = True
        for a, b, distance in ((-1, 0, vertical), (1, 0, vertical), (0, -1, horizontal), (0, 1, horizontal)):
            y, x = row + a, col + b
            if not (0 <= y < height and 0 <= x < width) or not valid[y * width + x]:
                slope_known = False
            elif sea[y * width + x]:
                neighbor = -values[y * width + x]
                slopes.append(abs(neighbor - depth) / distance)
        relief, fraction = None, None
        if result['descriptorCompatible']:
            box = known_box(row, col, max(1, round(1.8 / vertical)), max(1, round(1.8 / horizontal)))
            if box:
                top, left, bottom, right = box
                depths = [-values[y * width + x] for y in range(top, bottom) for x in range(left, right) if sea[y * width + x]]
                relief = round(max(depths) - min(depths), 2)
            box = known_box(row, col, max(1, round(3.15 / vertical)), max(1, round(3.15 / horizontal)))
            if box:
                top, left, bottom, right = box
                fraction = round(count(sea_sum, *box) / ((bottom - top) * (right - left)), 3)
        cells.append([row, col, round(depth, 2), round(max(slopes), 2) if slope_known and slopes else None,
                      relief, fraction])
    result['coverage'] = {'wetCells': sum(sea), 'landCells': sum(valid) - sum(sea), 'missingCells': len(valid) - sum(valid)}
    result['coverageStatus'] = 'partial' if result['coverage']['missingCells'] else 'complete'
    result['terrainMethod'] = 'Source-cell depth; cardinal slope in m/km; wet relief within ~1.8km and water fraction within ~3.15km radius boxes'
    return result


class TerrainCache:
    TTL = 90 * 24 * 3600
    TIMEOUT = 20

    def __init__(self, directory=DATA, limit_bytes=64 * 1024 * 1024, max_packs=256, opener=None, clock=None):
        self.directory = Path(directory)
        self.limit_bytes = limit_bytes
        self.max_packs = max_packs
        self.opener = opener or urllib.request.urlopen
        self.clock = clock or time.time
        self.lock = threading.RLock()
        self.inflight = {}
        self.slot = threading.BoundedSemaphore(1)
        self.backoff = self._load_backoff()

    def _load_backoff(self):
        try:
            data = json.loads((self.directory / 'provider-state.json').read_text())
            return {'attempts': min(20, max(0, int(data['attempts']))),
                    'retryAt': min(self.clock() + 86400, float(data['retryAt']))}
        except (OSError, ValueError, KeyError, TypeError):
            return {'attempts': 0, 'retryAt': 0}

    def _path(self, spec):
        return self.directory / (spec['gridSignature'] + '.bin')

    def _read(self, spec):
        path = self._path(spec)
        try:
            if path.stat().st_size > MAX_RESPONSE:
                return None
            with gzip.open(path, 'rb') as stream:
                if stream.read(len(MAGIC)) != MAGIC:
                    return None
                line = stream.readline(16385)
                if len(line) > 16384 or not line.endswith(b'\n'):
                    return None
                meta = json.loads(line)
                count = spec['grid']['width'] * spec['grid']['height']
                raw = stream.read(count * 4 + 1)
            if (meta.get('gridSignature') != spec['gridSignature'] or meta.get('grid') != spec['grid'] or
                    len(raw) != count * 4 or hashlib.sha256(raw).hexdigest() != meta.get('sha256')):
                return None
            fetched = float(meta['fetched'])
            if not math.isfinite(fetched) or fetched > self.clock() + 300:
                return None
            values = array.array('f')
            values.frombytes(raw)
            if sys.byteorder != 'little':
                values.byteswap()
            if any(math.isfinite(v) and not -12000 <= v <= 9000 for v in values):
                return None
            try:
                os.utime(path, None)
            except OSError:
                pass
            return values, fetched
        except (OSError, EOFError, ValueError, KeyError, TypeError, OverflowError):
            return None

    def _write(self, spec, values, fetched):
        raw = _little_bytes(values)
        meta = dict(spec, fetched=fetched, sha256=hashlib.sha256(raw).hexdigest())
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self._path(spec)
        temp = path.with_suffix('.tmp')
        try:
            with gzip.open(temp, 'wb') as stream:
                stream.write(MAGIC)
                stream.write(json.dumps(meta, separators=(',', ':')).encode() + b'\n')
                stream.write(raw)
            if temp.stat().st_size > self.limit_bytes:
                raise ValueError('Terrain pack exceeds disk budget')
            temp.replace(path)
            self._trim(path)
        finally:
            temp.unlink(missing_ok=True)

    def _trim(self, keep):
        files = [(p.stat().st_mtime, p.stat().st_size, p) for p in self.directory.glob('*.bin')]
        total, count = sum(size for _, size, _ in files), len(files)
        for _, size, path in sorted(files):
            if total <= self.limit_bytes and count <= self.max_packs:
                break
            if path == keep or path.stem in self.inflight:
                continue
            path.unlink(missing_ok=True)
            total -= size
            count -= 1

    def _failed(self, error):
        now = self.clock()
        attempts = min(20, self.backoff['attempts'] + 1)
        delay = min(3600, 30 * 2 ** min(attempts - 1, 7))
        if isinstance(error, urllib.error.HTTPError) and error.code in (429, 503):
            value = error.headers.get('Retry-After', '') if error.headers else ''
            try:
                delay = max(delay, float(value))
            except ValueError:
                try:
                    delay = max(delay, parsedate_to_datetime(value).timestamp() - now)
                except (ValueError, TypeError, OverflowError):
                    pass
        self.backoff = {'attempts': attempts, 'retryAt': now + min(86400, max(0, delay))}
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            path = self.directory / 'provider-state.json'
            temp = path.with_suffix('.tmp')
            temp.write_text(json.dumps(self.backoff))
            temp.replace(path)
        except OSError:
            pass

    def _fetch(self, spec):
        grid = spec['grid']
        west, south, east, north = spec['bounds']
        query = urllib.parse.urlencode([
            ('SERVICE', 'WCS'), ('VERSION', '2.0.1'), ('REQUEST', 'GetCoverage'),
            ('COVERAGEID', 'emodnet__mean'), ('FORMAT', 'image/tiff'),
            ('SUBSET', f'Long({west:.12g},{east:.12g})'),
            ('SUBSET', f'Lat({south:.12g},{north:.12g})'),
            ('SCALESIZE', f'i({grid["width"]}),j({grid["height"]})'),
            ('INTERPOLATION', 'http://www.opengis.net/def/interpolation/OGC/1/nearest-neighbor'),
        ])
        request = urllib.request.Request(SOURCE + '?' + query,
                    headers={'User-Agent': USER_AGENT, 'Accept': 'image/tiff'})
        with self.opener(request, timeout=self.TIMEOUT) as response:
            blob = response.read(MAX_RESPONSE + 1)
        return decode_geotiff(blob, grid, source_grid=True), self.clock()

    def _download(self, spec, event, progress=None):
        try:
            grid = spec['grid']
            parts = _parts(spec)
            values = array.array('f', [float('nan')]) * (grid['width'] * grid['height'])
            fetched = self.clock()
            for index, (row, col, child) in enumerate(parts):
                # Cancellation belongs to the caller; it is not a provider failure.
                if progress:
                    progress({'status': 'fetching', 'source': 'EMODnet', 'gridSignature': spec['gridSignature'],
                              'done': index, 'total': len(parts)})
                try:
                    cached = self._read(child) if child['gridSignature'] != spec['gridSignature'] else None
                    data, stamp = cached if cached and cached[1] + self.TTL > self.clock() else self._fetch(child)
                    if any(map(math.isfinite, data)) and child['gridSignature'] != spec['gridSignature']:
                        self._write(child, data, stamp)
                    width = child['grid']['width']
                    for y in range(child['grid']['height']):
                        start = (row + y) * grid['width'] + col
                        values[start:start + width] = data[y * width:(y + 1) * width]
                    fetched = min(fetched, stamp)
                except Exception as error:
                    with self.lock:
                        self._failed(error)
                    return None, None, 'Terrain download unavailable: ' + str(error)[:180]
            if progress:
                progress({'status': 'processing', 'source': 'EMODnet', 'gridSignature': spec['gridSignature'],
                          'done': len(parts), 'total': len(parts)})
            try:
                if not any(map(math.isfinite, values)):
                    raise ValueError('Provider returned no valid seabed data')
                self._write(spec, values, fetched)
                with self.lock:
                    self.backoff = {'attempts': 0, 'retryAt': 0}
                    (self.directory / 'provider-state.json').unlink(missing_ok=True)
                return values, fetched, None
            except Exception as error:
                with self.lock:
                    self._failed(error)
                return None, None, 'Terrain download unavailable: ' + str(error)[:180]
        finally:
            with self.lock:
                self.inflight.pop(spec['gridSignature'], None)
                event.set()
                self.slot.release()

    def terrain(self, bounds, spacing_m=800, allow_fetch=True, now=None, progress=None):
        spec = grid_for_bounds(bounds, spacing_m)
        if spec is None:
            return {'status': 'outside_coverage', 'reason': 'Outside EMODnet coverage', 'cells': [],
                    'grid': None, 'gridSignature': None, 'seaMask': '', 'validMask': '', 'cellFields': list(FIELDS)}
        current = self.clock() if now is None else (now.timestamp() if hasattr(now, 'timestamp') else float(now))
        if not math.isfinite(current):
            raise ValueError('Terrain time must be finite')
        cached = self._read(spec)
        if cached and cached[1] + self.TTL > current:
            return _result(spec, cached[0], status='available', retrieved_at=_utc(cached[1]), cache='hit')
        if len(_parts(spec)) > MAX_REQUESTS or spec['grid']['dx'] > 3 or spec['grid']['dy'] > 2:
            return _result(spec, cached[0] if cached else None, status='stale' if cached else 'zoom_required',
                           reason='Zoom in to calculate this area', retrieved_at=_utc(cached[1]) if cached else None)
        if not allow_fetch:
            return _result(spec, cached[0] if cached else None, status='stale' if cached else 'unavailable',
                           retrieved_at=_utc(cached[1]) if cached else None, reason='Terrain download disabled', cache='hit' if cached else 'miss')
        with self.lock:
            event = self.inflight.get(spec['gridSignature'])
            owner = False
            reason = None
            if event is None:
                newer = self._read(spec)
                if newer and newer[1] + self.TTL > current:
                    return _result(spec, newer[0], status='available', retrieved_at=_utc(newer[1]), cache='coalesced')
                if self.backoff['retryAt'] > current:
                    reason = 'Terrain provider retry is delayed'
                elif not self.slot.acquire(blocking=False):
                    reason = 'Another terrain region is downloading'
                else:
                    event = threading.Event()
                    self.inflight[spec['gridSignature']] = event
                    owner = True
            if reason:
                return _result(spec, cached[0] if cached else None, status='stale' if cached else 'pending',
                               reason=reason, retrieved_at=_utc(cached[1]) if cached else None,
                               retryAt=_utc(self.backoff['retryAt']) if self.backoff['retryAt'] > current else None)
        if cached:
            if owner:
                threading.Thread(target=self._download, args=(spec, event), daemon=True).start()
            return _result(spec, cached[0], status='stale', reason='Refreshing cached terrain',
                           retrieved_at=_utc(cached[1]), refreshing=True)
        if owner:
            values, fetched, error = self._download(spec, event, progress)
            return _result(spec, values, status='available' if values is not None else 'unavailable',
                           reason=error, retrieved_at=_utc(fetched) if fetched else None,
                           retryAt=_utc(self.backoff['retryAt']) if self.backoff['retryAt'] > current else None)
        if event.wait(self.TIMEOUT + 2):
            cached = self._read(spec)
            if cached:
                return _result(spec, cached[0], status='available', retrieved_at=_utc(cached[1]), cache='coalesced')
        return _result(spec, status='pending', reason='Terrain region is not available yet')


_CACHES = {}
_CACHES_LOCK = threading.Lock()


def terrain(bounds, spacing_m=800, allow_fetch=True, cache_dir=None, now=None, progress=None):
    """Return one bounded terrain pack for [west, south, east, north]."""
    directory = Path(cache_dir) if cache_dir is not None else DATA
    key = str(directory.resolve())
    with _CACHES_LOCK:
        if key not in _CACHES:
            _CACHES[key] = TerrainCache(directory)
        cache = _CACHES[key]
    return cache.terrain(bounds, spacing_m, allow_fetch, now, progress)
