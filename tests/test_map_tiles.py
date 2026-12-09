import io
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run


PNG = b'\x89PNG\r\n\x1a\n' + b'fixture-image'


class MapTileTest(unittest.TestCase):
    def test_tile_cache_stops_repeated_fetches(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(run, 'MAP_TILE_CACHE', Path(folder)):
                requests = []
                class Response(io.BytesIO):
                    def __enter__(self): return self
                    def __exit__(self, *args): return False
                def fake_get(request, timeout):
                    requests.append(request)
                    return Response(PNG)
                with patch.object(run.urllib.request, 'urlopen', side_effect=fake_get):
                    self.assertEqual(run.get_map_tile(9, 285, 114, 'http://127.0.0.1:8765/?token=example'), PNG)
                    self.assertEqual(run.get_map_tile(9, 285, 114, 'http://127.0.0.1:8765/?token=example'), PNG)
                self.assertEqual(len(requests), 1)
                self.assertEqual(requests[0].full_url,
                                 'https://tile.openstreetmap.org/9/285/114.png')
                self.assertIn('WhaleSpotter', requests[0].headers['User-agent'])
                self.assertEqual(requests[0].headers['Referer'], 'http://127.0.0.1:8765/')

    def test_invalid_map_coordinates_are_rejected(self):
        for args in [(0, 0, 0), (15, 0, 0), (9, -1, 113), (9, 512, 113)]:
            with self.subTest(args=args):
                with self.assertRaises(ValueError):
                    run.get_map_tile(*args)

    def test_depth_request_uses_web_mercator_bbox(self):
        with tempfile.TemporaryDirectory() as folder:
            captured = []
            class Response(io.BytesIO):
                def __enter__(self): return self
                def __exit__(self, *args): return False
            def fake_get(request, timeout):
                captured.append(request.full_url)
                return Response(PNG)
            with patch.object(run, 'DEPTH_TILE_CACHE', Path(folder)), patch.object(
                    run.urllib.request, 'urlopen', side_effect=fake_get):
                self.assertEqual(run.get_depth_tile(9, 285, 114), PNG)
            self.assertEqual(len(captured), 1)
            self.assertIn('ows.emodnet-bathymetry.eu/wms?', captured[0])
            self.assertIn('BBOX=', captured[0])
            self.assertIn('mean_multicolour', captured[0])

    def test_local_http_tile_route(self):
        with patch.object(run, 'get_map_tile', return_value=PNG):
            server = ThreadingHTTPServer(('127.0.0.1', 0), run.Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                port = server.server_address[1]
                with urllib.request.urlopen(
                    f'http://127.0.0.1:{port}/map/tiles/9/285/114.png',
                    timeout=5
                ) as response:
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.headers['Content-Type'], 'image/png')
                    self.assertEqual(response.read(), PNG)
                with self.assertRaises(urllib.error.HTTPError) as exc:
                    urllib.request.urlopen(
                        f'http://127.0.0.1:{port}/map/tiles/9/999/114.png',
                        timeout=5
                    )
                self.assertEqual(exc.exception.code, 400)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_map_assets_exist_without_external_library_dependencies(self):
        root = Path(__file__).resolve().parents[1]
        script = (root / 'map-core.js').read_text(encoding='utf-8')
        html = (root / 'index.html').read_text(encoding='utf-8')
        self.assertIn('window.WhaleMap=WhaleMap', script)
        self.assertIn('src="/map-core.js"', html)
        self.assertIn('href="/map.css"', html)
        self.assertNotIn('leaflet.js', html)
        self.assertNotIn('maplibre-gl.js', html)


if __name__ == '__main__':
    unittest.main()
