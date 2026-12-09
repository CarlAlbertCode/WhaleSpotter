import array
import base64
import gzip
import io
import math
import struct
import tempfile
import threading
import time
import unittest
import urllib.error
from urllib.parse import parse_qs, urlsplit
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import norway_terrain as terrain


def fixture(grid, values, order='>', tiled=True, nodata=None, compression=1):
    width, height = grid['width'], grid['height']
    block_width, block_height = (min(16, width), min(16, height)) if tiled else (width, min(8, height))
    blocks = []
    for y in range(0, height, block_height):
        for x in range(0, width, block_width):
            samples = [values[(y + a) * width + x + b] if y + a < height and x + b < width else 0.
                       for a in range(block_height) for b in range(block_width)]
            blocks.append(struct.pack(order + str(len(samples)) + 'f', *samples))
    matrix = (grid['dx'], 0., 0., grid['west'], 0., -grid['dy'], 0., grid['north'],
              0., 0., 0., 0., 0., 0., 0., 1.)
    tags = {256: (3, (width,)), 257: (3, (height,)), 258: (3, (32,)),
            259: (3, (compression,)), 262: (3, (1,)), 277: (3, (1,)), 339: (3, (3,)),
            34264: (12, matrix), 34735: (3, (1, 1, 0, 3, 1024, 0, 1, 2, 1025, 0, 1, 1, 2048, 0, 1, 4326))}
    offsets_tag, lengths_tag = (324, 325) if tiled else (273, 279)
    tags[offsets_tag] = (4, tuple(0 for _ in blocks))
    tags[lengths_tag] = (4, tuple(len(block) for block in blocks))
    if tiled:
        tags.update({322: (3, (block_width,)), 323: (3, (block_height,))})
    else:
        tags[278] = (4, (block_height,))
    if nodata is not None:
        tags[42113] = (2, (str(nodata) + '\0').encode())
    formats = {2: 'c', 3: 'H', 4: 'I', 12: 'd'}
    start = 8 + 2 + 12 * len(tags) + 4
    output = bytearray(start)
    output[:8] = (b'MM' if order == '>' else b'II') + struct.pack(order + 'HI', 42, 8)
    struct.pack_into(order + 'H', output, 8, len(tags))
    addresses = {}
    for i, (tag, (kind, vals)) in enumerate(sorted(tags.items())):
        raw = vals if kind == 2 else struct.pack(order + formats[kind] * len(vals), *vals)
        position = 10 + i * 12
        struct.pack_into(order + 'HHI', output, position, tag, kind, len(vals))
        if len(raw) <= 4:
            address = position + 8
            output[address:address + len(raw)] = raw
        else:
            address = len(output)
            struct.pack_into(order + 'I', output, position + 8, address)
            output.extend(raw)
        addresses[tag] = address
    offsets = []
    for block in blocks:
        offsets.append(len(output))
        output.extend(block)
    struct.pack_into(order + 'I' * len(offsets), output, addresses[offsets_tag], *offsets)
    return bytes(output)


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class TerrainTest(unittest.TestCase):
    bounds = [21.8, 70., 22., 70.2]

    def test_region_quantization_and_large_view_budget(self):
        spec = terrain.grid_for_bounds([4., 57.5, 32., 72.], 800)
        grid = spec['grid']
        self.assertLessEqual(max(grid['width'], grid['height']), terrain.MAX_DIM)
        self.assertLessEqual(grid['width'] * grid['height'], terrain.MAX_CELLS)
        self.assertGreater(spec['sampleSpacingM'], 800)
        self.assertEqual(spec['gridSignature'], terrain.grid_for_bounds([4., 57.5, 32., 72.], 800)['gridSignature'])
        self.assertNotEqual(spec['gridSignature'], terrain.grid_for_bounds(self.bounds)['gridSignature'])
        self.assertIsNone(terrain.grid_for_bounds([-120., 40., -100., 50.]))
        for value in ([22., 70., 21., 71.], [21., float('nan'), 22., 71.]):
            with self.assertRaises(ValueError):
                terrain.grid_for_bounds(value)

    def test_provider_tiled_float32_and_strip_endianness(self):
        grid = {'west': 21., 'north': 70., 'dx': .01, 'dy': .01, 'width': 19, 'height': 17}
        values = [-float(i + 1) for i in range(19 * 17)]
        values[2], values[3], values[4] = 10., float('nan'), -9999.
        for order, tiled in [('>', True), ('<', True), ('>', False), ('<', False)]:
            decoded = terrain.decode_geotiff(fixture(grid, values, order, tiled, nodata=-9999), grid)
            self.assertEqual(decoded[0], -1.)
            self.assertEqual(decoded[-1], values[-1])
            self.assertEqual(decoded[2], 10.)
            self.assertTrue(math.isnan(decoded[3]))
            self.assertTrue(math.isnan(decoded[4]))

    def test_decoder_rejects_truncation_wrong_grid_and_encoding(self):
        grid = {'west': 21., 'north': 70., 'dx': .01, 'dy': .01, 'width': 8, 'height': 8}
        blob = fixture(grid, [-5.] * 64)
        for bad in [blob[:25], blob[:-1], b'<html>unavailable</html>', fixture(grid, [-5.] * 64, compression=5)]:
            with self.assertRaises(ValueError):
                terrain.decode_geotiff(bad, grid)
        with self.assertRaises(ValueError):
            terrain.decode_geotiff(blob, dict(grid, west=22.))
        with self.assertRaises(ValueError):
            terrain.decode_geotiff(blob, dict(grid, width=192, height=192))

    def test_land_and_unknown_are_distinct_and_isolated_water_is_retained(self):
        spec = {'grid': {'west': 21., 'north': 70., 'dx': .01, 'dy': .01, 'width': 3, 'height': 3},
                'gridSignature': 'test', 'sampleSpacingM': 800}
        values = array.array('f', [-10., 2., -20., 2., float('nan'), 2., 0., 2., -30.])
        result = terrain._result(spec, values, status='available')
        self.assertEqual([(c[0], c[1]) for c in result['cells']], [(0, 0), (0, 2), (2, 2)])
        self.assertEqual(result['coverage'], {'wetCells': 3, 'landCells': 5, 'missingCells': 1})
        sea, valid = base64.b64decode(result['seaMask']), base64.b64decode(result['validMask'])
        self.assertFalse(sea[0] & (1 << 6))
        self.assertTrue(valid[0] & (1 << 6))
        self.assertFalse(valid[0] & (1 << 3))
        self.assertTrue(all(c[3:] == [None, None, None] for c in result['cells']))

    def test_network_pack_reuse_and_corruption_detection(self):
        spec = terrain.grid_for_bounds(self.bounds)
        blob = fixture(spec['grid'], [-100.] * (spec['grid']['width'] * spec['grid']['height']))
        calls = []
        def opener(request, timeout):
            calls.append(request)
            return Response(blob)
        with tempfile.TemporaryDirectory() as folder:
            cache = terrain.TerrainCache(folder, opener=opener)
            first = cache.terrain(self.bounds)
            second = cache.terrain(self.bounds, allow_fetch=False)
            self.assertEqual(first['status'], 'available')
            self.assertEqual(first['terrainSignature'], second['terrainSignature'])
            self.assertEqual(len(calls), 1)
            self.assertIn('User-agent', calls[0].headers)
            query = parse_qs(urlsplit(calls[0].full_url).query)
            self.assertEqual(query['VERSION'], ['2.0.1'])
            self.assertEqual(query['COVERAGEID'], ['emodnet__mean'])
            self.assertEqual(len(query['SUBSET']), 2)
            self.assertEqual(query['SCALESIZE'],
                             [f'i({spec["grid"]["width"]}),j({spec["grid"]["height"]})'])
            path = cache._path(spec)
            raw = gzip.decompress(path.read_bytes())
            path.write_bytes(gzip.compress(raw[:-1] + bytes([raw[-1] ^ 1])))
            bad = cache.terrain(self.bounds, allow_fetch=False)
            self.assertEqual(bad['status'], 'unavailable')
            self.assertEqual(bad['cells'], [])

    def test_provider_grid_snapping_preserves_the_requested_cell_locations(self):
        requested = {'west':21., 'north':70., 'dx':.001, 'dy':.001, 'width':4, 'height':2}
        source = dict(requested, west=20.9994)
        pixels = [-1., -2., -3., -4., -5., -6., -7., -8.]
        values = terrain.decode_geotiff(fixture(source, pixels), requested, source_grid=True)
        self.assertEqual(list(values)[:3], [-2., -3., -4.])
        self.assertTrue(math.isnan(values[3]))
        with self.assertRaises(ValueError):
            terrain.decode_geotiff(fixture(dict(source, west=18.), pixels), requested, source_grid=True)

    def test_coalesces_same_region_requests(self):
        spec = terrain.grid_for_bounds(self.bounds)
        blob = fixture(spec['grid'], [-100.] * (spec['grid']['width'] * spec['grid']['height']))
        entered, release = threading.Event(), threading.Event()
        calls = []
        def opener(request, timeout):
            calls.append(request)
            entered.set()
            release.wait(3)
            return Response(blob)
        with tempfile.TemporaryDirectory() as folder, ThreadPoolExecutor(max_workers=4) as pool:
            cache = terrain.TerrainCache(folder, opener=opener)
            futures = [pool.submit(cache.terrain, self.bounds)]
            self.assertTrue(entered.wait(1))
            futures.extend(pool.submit(cache.terrain, self.bounds) for _ in range(3))
            time.sleep(.05)
            release.set()
            results = [f.result(5) for f in futures]
            self.assertEqual(len(calls), 1)
            self.assertTrue(all(r['status'] == 'available' for r in results))

    def test_failure_backoff_persists_and_preserves_cached_pack(self):
        clock = [1800000000.]
        spec = terrain.grid_for_bounds(self.bounds)
        values = array.array('f', [-100.]) * (spec['grid']['width'] * spec['grid']['height'])
        calls = []
        def failing(request, timeout):
            calls.append(request)
            raise urllib.error.HTTPError(request.full_url, 429, 'rate limited', {'Retry-After': '600'}, None)
        with tempfile.TemporaryDirectory() as folder:
            cache = terrain.TerrainCache(folder, opener=failing, clock=lambda: clock[0])
            cache._write(spec, values, clock[0] - cache.TTL - 1)
            result = cache.terrain(self.bounds)
            self.assertEqual(result['status'], 'stale')
            deadline = time.monotonic() + 3
            while cache.inflight and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertEqual(len(calls), 1)
            again = terrain.TerrainCache(folder, opener=failing, clock=lambda: clock[0])
            other = again.terrain([24., 70., 24.2, 70.2])
            self.assertEqual(other['status'], 'pending')
            self.assertEqual(len(calls), 1)
            self.assertEqual(again.backoff['retryAt'], clock[0] + 600)
            self.assertEqual(len(again.terrain(self.bounds)['cells']), len(result['cells']))

    def test_disk_cache_removes_old_packs_within_count_and_byte_limits(self):
        with tempfile.TemporaryDirectory() as folder:
            cache = terrain.TerrainCache(folder, max_packs=2, limit_bytes=100000)
            for longitude in (20., 22., 24.):
                spec = terrain.grid_for_bounds([longitude, 70., longitude + .2, 70.2])
                values = array.array('f', [-100.]) * (spec['grid']['width'] * spec['grid']['height'])
                cache._write(spec, values, cache.clock())
            files = list(Path(folder).glob('*.bin'))
            self.assertEqual(len(files), 2)
            self.assertLessEqual(sum(p.stat().st_size for p in files), cache.limit_bytes)
            self.assertIsNotNone(cache._read(spec))

    def test_empty_provider_result_does_not_replace_stale_valid_pack(self):
        spec = terrain.grid_for_bounds(self.bounds)
        count = spec['grid']['width'] * spec['grid']['height']
        empty = fixture(spec['grid'], [float('nan')] * count)
        with tempfile.TemporaryDirectory() as folder:
            cache = terrain.TerrainCache(folder, opener=lambda request, timeout: Response(empty))
            cache._write(spec, array.array('f', [-100.]) * count, cache.clock() - cache.TTL - 10)
            result = cache.terrain(self.bounds)
            self.assertEqual(result['status'], 'stale')
            deadline = time.monotonic() + 3
            while cache.inflight and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertEqual(cache._read(spec)[0][0], -100.)
            self.assertEqual(len(cache.terrain(self.bounds, allow_fetch=False)['cells']), count)

    def test_disk_byte_budget_is_enforced_independently_of_pack_count(self):
        with tempfile.TemporaryDirectory() as folder:
            cache = terrain.TerrainCache(folder, max_packs=256)
            for index, longitude in enumerate((20., 22., 24., 26.)):
                spec = terrain.grid_for_bounds([longitude, 70., longitude + .2, 70.2])
                values = array.array('f', [-float(i + 1) for i in range(spec['grid']['width'] * spec['grid']['height'])])
                cache._write(spec, values, cache.clock())
                if index == 0:
                    cache.limit_bytes = cache._path(spec).stat().st_size * 2
            files = list(Path(folder).glob('*.bin'))
            self.assertLess(len(files), 4)
            self.assertLessEqual(sum(p.stat().st_size for p in files), cache.limit_bytes)
            self.assertIsNotNone(cache._read(spec))

    def test_descriptors_keep_physical_neighborhood_and_mark_coarse_incompatible(self):
        for spacing in (450, 800, 1600):
            grid = {'west': 21., 'north': 70., 'dx': spacing / (111200 * math.cos(math.radians(70))),
                    'dy': spacing / 111200, 'width': 31, 'height': 31}
            spec = terrain._spec(grid, spacing)
            values = array.array('f', [-100. - col * spacing / 1000 * 10 for row in range(31) for col in range(31)])
            result = terrain._result(spec, values, status='available')
            center = next(c for c in result['cells'] if c[:2] == [15, 15])
            self.assertEqual(result['descriptorCompatible'], spacing <= 900)
            self.assertIsNone(result['cells'][0][4])
            if spacing <= 900:
                self.assertAlmostEqual(center[3], 10., delta=.2)
                self.assertAlmostEqual(center[4], 36., delta=4.)
                self.assertEqual(center[5], 1.)
            else:
                self.assertIsNone(center[4])
                self.assertIsNone(center[5])

    def test_cancellation_propagates_without_backoff_or_leaked_slot(self):
        class Superseded(Exception):
            pass
        def cancel(progress):
            raise Superseded('view changed')
        calls = []
        with tempfile.TemporaryDirectory() as folder:
            cache = terrain.TerrainCache(folder, opener=lambda *args, **kwargs: calls.append(args))
            with self.assertRaises(Superseded):
                cache.terrain(self.bounds, progress=cancel)
            self.assertFalse(calls)
            self.assertFalse(cache.inflight)
            self.assertEqual(cache.backoff['attempts'], 0)
            self.assertTrue(cache.slot.acquire(blocking=False))
            cache.slot.release()

    def test_wide_view_is_chunked_and_country_overview_needs_zoom(self):
        bounds = [18., 69.5, 31.5, 71.5]
        spec = terrain.grid_for_bounds(bounds)
        parts = terrain._parts(spec)
        self.assertGreater(len(parts), 1)
        self.assertLessEqual(len(parts), terrain.MAX_REQUESTS)
        self.assertTrue(all(p['bounds'][2] - p['bounds'][0] <= 3.01 and
                            p['bounds'][3] - p['bounds'][1] <= 2.01 for _, _, p in parts))
        calls = []
        def opener(request, timeout):
            _, _, child = parts[len(calls)]
            calls.append(request)
            count = child['grid']['width'] * child['grid']['height']
            return Response(fixture(child['grid'], [-100. - len(calls)] * count))
        with tempfile.TemporaryDirectory() as folder:
            cache = terrain.TerrainCache(folder, opener=opener)
            result = cache.terrain(bounds)
            self.assertEqual(result['status'], 'available')
            self.assertEqual(len(calls), len(parts))
            self.assertEqual(len(result['cells']), spec['grid']['width'] * spec['grid']['height'])
            for index, (row, col, _) in enumerate(parts):
                cell = next(c for c in result['cells'] if c[:2] == [row, col])
                self.assertEqual(cell[2], 101. + index)
            large = cache.terrain([4., 57.5, 32., 72.])
            self.assertEqual(large['status'], 'zoom_required')
            self.assertEqual(len(calls), len(parts))


if __name__ == '__main__':
    unittest.main()
