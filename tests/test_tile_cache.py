import io
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from tile_cache import TileCache

PNG=b'\x89PNG\r\n\x1a\nfixture'

class Response(io.BytesIO):
    def __init__(self,content=PNG,headers=None):super().__init__(content);self.headers=headers or {}

class TileCacheTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.path=self.root/'9'/'285'/'114.png'
        self.cache=TileCache();self.cache.trim_at[self.root]=float('inf')
        self.request=urllib.request.Request('https://tile.example/9/285/114.png')
    def saved(self):
        self.path.parent.mkdir(parents=True);self.path.write_bytes(PNG)
        os.utime(self.path,(0,0))
    def test_stale_tile_returns_before_network_and_revalidates_conditionally(self):
        self.saved();self.path.with_suffix('.json').write_text(json.dumps({'expires':0,'etag':'"tile"'}))
        entered=threading.Event();release=threading.Event()
        def fetch(request,timeout):
            self.assertEqual(request.headers['If-none-match'],'"tile"')
            entered.set();release.wait(2)
            raise urllib.error.HTTPError(request.full_url,304,'unchanged',{'Cache-Control':'max-age=86400'},None)
        with patch('urllib.request.urlopen',side_effect=fetch) as call:
            try:
                self.assertEqual(self.cache.get(self.path,self.request),PNG)
                self.assertTrue(entered.wait(1))
                self.assertEqual(self.cache.get(self.path,self.request),PNG)
                event=self.cache.inflight[self.path]
                self.assertFalse(event.is_set())
            finally:release.set();event.wait(2)
            self.assertEqual(call.call_count,1)
        self.assertGreater(self.cache.metadata(self.path)['expires'],time.time()+86000)
    def test_offline_reads_old_cache_and_never_attempts_external_requests(self):
        self.saved()
        with patch('urllib.request.urlopen') as call:
            self.assertEqual(self.cache.get(self.path,self.request,online=False),PNG)
            with self.assertRaises(ConnectionError):self.cache.get(self.path.with_name('115.png'),self.request,online=False)
            call.assert_not_called()
    def test_simultaneous_requests_download_same_tile_once(self):
        entered=threading.Event();release=threading.Event()
        def fetch(*args,**kwargs):entered.set();release.wait(2);return Response()
        with patch('urllib.request.urlopen',side_effect=fetch) as call,ThreadPoolExecutor(max_workers=8) as pool:
            futures=[pool.submit(self.cache.get,self.path,self.request) for _ in range(8)]
            self.assertTrue(entered.wait(1));release.set()
            self.assertTrue(all(f.result(3)==PNG for f in futures));self.assertEqual(call.call_count,1)
    def test_rate_limit_pauses_entire_tile_host(self):
        error=urllib.error.HTTPError(self.request.full_url,429,'limited',{'Retry-After':'90'},None)
        with patch('urllib.request.urlopen',side_effect=error) as call:
            with self.assertRaises(urllib.error.HTTPError):self.cache.get(self.path,self.request)
            with self.assertRaises(ConnectionError):self.cache.get(self.path.with_name('115.png'),self.request)
            self.assertEqual(call.call_count,1)
        self.assertGreater(self.cache.failures['tile.example'][1]-time.monotonic(),89)
    def test_cache_policy_and_size_bound(self):
        expires=self.cache.expiry({'Cache-Control':'public, max-age=100','Age':'30'})
        self.assertAlmostEqual(expires-time.time(),70,delta=1)
        self.assertLessEqual(self.cache.expiry({'Cache-Control':'no-cache'}),time.time())
        self.saved()
        for i in range(10):self.path.with_name(str(i)+'.png').write_bytes(PNG*10)
        self.cache.LIMIT_BYTES=200;self.cache.trim(self.root)
        self.assertLessEqual(sum(p.stat().st_size for p in self.root.glob('*/*/*.png')),200)

    def test_success_already_in_flight_cannot_erase_provider_retry_after(self):
        self.cache.failures['tile.example']=(1,time.monotonic()+90,True)
        event=threading.Event();self.cache.slots.acquire()
        with patch('urllib.request.urlopen',return_value=Response()):
            self.cache._refresh(self.path,self.request,{},event,True)
        self.assertGreater(self.cache.failures['tile.example'][1]-time.monotonic(),89)
    def test_no_store_response_is_not_persisted(self):
        with patch('urllib.request.urlopen',return_value=Response(headers={'Cache-Control':'no-store'})):
            self.assertEqual(self.cache.get(self.path,self.request),PNG)
        self.assertFalse(self.path.exists())

    def test_tile_completed_between_cache_read_and_lock_is_not_downloaded_twice(self):
        def metadata(path):
            if not path.exists():
                path.parent.mkdir(parents=True);path.write_bytes(PNG)
                return {}
            return {'expires':time.time()+3600}
        with patch.object(self.cache,'metadata',side_effect=metadata),patch('urllib.request.urlopen') as call:
            self.assertEqual(self.cache.get(self.path,self.request),PNG)
            call.assert_not_called()
