import os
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


class MobileSecurityTest(unittest.TestCase):
    def test_local_phone_server_requires_its_session_cookie(self):
        server = ThreadingHTTPServer(('127.0.0.1', 0), run.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f'http://127.0.0.1:{server.server_port}'
        try:
            for headers in ({'Host':'example.com'}, {'Origin':'https://example.com'},
                            {'Sec-Fetch-Site':'cross-site'}):
                request = urllib.request.Request(base + '/api/bootstrap', headers=headers)
                with self.assertRaises(urllib.error.HTTPError) as denied:
                    urllib.request.urlopen(request)
                self.assertEqual(denied.exception.code, 403)
            with patch.dict(os.environ, {'WHALESPOTTER_SESSION_TOKEN': 'private-test-token'}):
                with self.assertRaises(urllib.error.HTTPError) as denied:
                    urllib.request.urlopen(base + '/map-core.js')
                self.assertEqual(denied.exception.code, 403)
                with urllib.request.urlopen(base + '/?token=private-test-token') as response:
                    self.assertEqual(response.status, 200)
                    cookie = response.headers.get('Set-Cookie')
                self.assertIn('HttpOnly', cookie)
                with urllib.request.urlopen(urllib.request.Request(
                        base + '/map-core.js', headers={'Cookie': cookie.split(';')[0]})) as response:
                    self.assertEqual(response.status, 200)
                with self.assertRaises(urllib.error.HTTPError) as denied:
                    urllib.request.urlopen(urllib.request.Request(
                        base + '/api/sighting', data=b'{}'))
                self.assertEqual(denied.exception.code, 403)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == '__main__':
    unittest.main()
