import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import run


class AISSettingsTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        root = Path(self.folder.name)
        (root/'data').mkdir()
        self.patches = [patch.object(run,'ROOT',root), patch.object(run,'DATA',root/'data'),
                        patch.dict(os.environ,{},clear=True),
                        patch.object(run,'BARENTSWATCH_TOKEN',{'value':None,'expires':0}),
                        patch.object(run,'LAST_PAYLOAD',None),patch.object(run,'LAST_REQUEST',0),
                        patch.object(run,'AIS_COOLDOWN_UNTIL',0)]
        for item in self.patches:item.start()
        self.config = {'mode':'barentswatch','clientId':'test@example.com:WhaleSpotter',
                       'clientSecret':'test-local-secret'}

    def tearDown(self):
        for item in reversed(self.patches):item.stop()
        self.folder.cleanup()

    def test_settings_persist_without_returning_credentials(self):
        result = run.save_ais_settings(self.config)
        self.assertEqual(result,{'mode':'barentswatch'})
        self.assertEqual(run.ais_settings_status(), result)
        path = run.DATA/'ais_settings.json'
        self.assertEqual(path.stat().st_mode & 0o777,0o600)
        os.environ.pop('BARENTSWATCH_CLIENT_ID')
        os.environ.pop('BARENTSWATCH_CLIENT_SECRET')
        run.load_environment()
        self.assertTrue(run.barentswatch_configured())
        self.assertEqual(os.environ['BARENTSWATCH_CLIENT_SECRET'],self.config['clientSecret'])

    def test_public_mode_removes_app_secret_and_overrides_pc_environment(self):
        run.save_ais_settings(self.config)
        run.save_ais_settings({'mode':'public'})
        (run.ROOT/'.env').write_text('BARENTSWATCH_CLIENT_ID=old\nBARENTSWATCH_CLIENT_SECRET=old\n')
        run.load_environment()
        self.assertFalse(run.barentswatch_configured())
        self.assertEqual(json.loads((run.DATA/'ais_settings.json').read_text()),{'mode':'public'})

    def test_invalid_update_preserves_working_configuration(self):
        run.save_ais_settings(self.config)
        for bad in [{'mode':'unknown'}, {'mode':'barentswatch','clientId':'x','clientSecret':''},
                    dict(self.config,clientId='a\nb')]:
            with self.assertRaises(ValueError):run.save_ais_settings(bad)
        self.assertEqual(json.loads((run.DATA/'ais_settings.json').read_text()),self.config)

    def test_unchanged_settings_do_not_bypass_provider_cooldown(self):
        run.save_ais_settings({'mode':'public'})
        run.AIS_COOLDOWN_UNTIL = 5000
        run.save_ais_settings({'mode':'public'})
        self.assertEqual(run.AIS_COOLDOWN_UNTIL,5000)
        run.save_ais_settings(self.config)
        self.assertEqual(run.AIS_COOLDOWN_UNTIL,0)

    def test_http_settings_requires_json_and_same_origin(self):
        server = ThreadingHTTPServer(('127.0.0.1',0),run.Handler)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        url = 'http://127.0.0.1:'+str(server.server_port)
        try:
            cases = [({'Content-Type':'text/plain'}, 415),
                     ({'Content-Type':'application/json','Origin':'https://unrelated.example'}, 403)]
            for headers, status in cases:
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    urllib.request.urlopen(urllib.request.Request(url+'/api/ais-settings',
                        data=json.dumps(self.config).encode(),headers=headers))
                self.assertEqual(caught.exception.code,status)
            with urllib.request.urlopen(urllib.request.Request(url+'/api/ais-settings',
                    data=json.dumps(self.config).encode(),headers={'Content-Type':'application/json','Origin':url})) as r:
                self.assertEqual(json.load(r),{'mode':'barentswatch'})
        finally:
            server.shutdown()
            server.server_close()


if __name__ == '__main__':
    unittest.main()
