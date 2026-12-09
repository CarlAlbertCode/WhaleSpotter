import gzip,json,tempfile,threading,unittest,urllib.request,urllib.error
from pathlib import Path
from datetime import datetime,timezone,timedelta
from http.server import ThreadingHTTPServer
from unittest.mock import patch
import run

class HeatmapLoadingTest(unittest.TestCase):
    def setUp(self):
        self.auth=patch.dict(run.os.environ,{'WHALESPOTTER_SESSION_TOKEN':''});self.auth.start()
        self.server=ThreadingHTTPServer(('127.0.0.1',0),run.Handler)
        threading.Thread(target=self.server.serve_forever,daemon=True).start()
        self.url='http://127.0.0.1:'+str(self.server.server_port)
    def tearDown(self):self.server.shutdown();self.server.server_close();self.auth.stop()
    def get(self,path):
        with urllib.request.urlopen(self.url+path) as r:return json.load(r)
    def test_cached_preview_rejects_expired_data_and_uses_seed(self):
        with tempfile.TemporaryDirectory() as d,patch.object(run,'DATA',Path(d)):
            for name,age in [('heatmap_preview.bin',72),('heatmap_seed.bin',1)]:
                with gzip.open(Path(d)/name,'wt') as f:json.dump({'forecastAt':(datetime.now(timezone.utc)-timedelta(hours=age)).isoformat(),'cells':[[1,1,8]],'from':name},f)
            self.assertEqual(self.get('/api/heatmap-preview')['heatmap']['from'],'heatmap_seed.bin')
            (Path(d)/'heatmap_seed.bin').unlink()
            self.assertIsNone(self.get('/api/heatmap-preview')['heatmap'])
    def test_failed_calculation_returns_retryable_response(self):
        with patch.object(run,'query_analysis',side_effect=ValueError('test failure')):
            with self.assertRaises(urllib.error.HTTPError) as caught:self.get('/api/analyze?habitat=1')
            self.assertEqual(caught.exception.code,503)
            self.assertEqual(json.load(caught.exception)['code'],'ValueError')
