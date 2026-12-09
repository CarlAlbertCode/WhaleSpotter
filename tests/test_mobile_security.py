import http.cookiejar
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run


class MobileSecurityTest(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), run.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f'http://127.0.0.1:{self.server.server_port}'
        self.addCleanup(self.thread.join, 5)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def denied(self, path, status, *, headers=None, data=None, open_request=urllib.request.urlopen):
        request = urllib.request.Request(self.base + path, headers=headers or {}, data=data)
        with self.assertRaises(urllib.error.HTTPError) as error:
            open_request(request, timeout=3)
        self.assertEqual(error.exception.code, status)
        error.exception.close()

    def test_local_routes_require_the_app_origin(self):
        for headers in ({'Host':'example.com'}, {'Host':'127.0.0.1:1'},
                        {'Origin':'https://example.com'}, {'Sec-Fetch-Site':'same-site'},
                        {'Sec-Fetch-Site':'cross-site'}):
            with self.subTest(headers=headers):
                self.denied('/api/bootstrap', 403, headers=headers)

    def test_local_phone_server_requires_its_session_cookie(self):
        self.server.session_token = 'test-session'
        self.denied('/app.js', 403)
        self.denied('/api/sighting', 403, data=b'{}')
        self.denied('/', 403, headers={'X-WhaleSpotter-Session':'incorrect'})
        cookies = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cookies))
        request = urllib.request.Request(self.base + '/', headers={'X-WhaleSpotter-Session':'test-session'})
        with opener.open(request, timeout=3) as response:
            self.assertEqual(response.geturl(), self.base + '/')
            self.assertIn('HttpOnly', response.headers['Set-Cookie'])
            self.assertIn('SameSite=Strict', response.headers['Set-Cookie'])
            self.assertIn("frame-ancestors 'none'", response.headers['Content-Security-Policy'])
            self.assertIn("script-src 'self'", response.headers['Content-Security-Policy'])
        with opener.open(self.base + '/app.js', timeout=3) as response:
            self.assertEqual(response.status, 200)
        self.denied('/api/import', 403, data=b'mmsi,lat,lon', headers={'X-Filename':'test.csv'}, open_request=opener.open)

    def test_report_request_limits(self):
        self.denied('/api/sighting', 415, data=b'{}')
        self.denied('/api/sighting', 413, data=b' ' * 8193,
                    headers={'Content-Type':'application/json'})


if __name__ == '__main__':
    unittest.main()
