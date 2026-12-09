import io
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run


class BarentsWatchTest(unittest.TestCase):
    def test_live_response_uses_standard_track_schema(self):
        items = [
            {'mmsi':990000101,'name':'EXAMPLE A','shipType':49,'shipLength':26,
             'latitude':70.09,'longitude':21.34,'speedOverGround':3.1,
             'courseOverGround':123.4,'trueHeading':511,
             'msgtime':'2026-11-04T13:45:00Z'},
            {'mmsi':257991111,'name':'FISHING','shipType':30,'shipLength':20,
             'latitude':70.10,'longitude':21.35,'speedOverGround':2.0,
             'msgtime':'2026-11-04T13:46:00Z'},
            {'mmsi':990000101,'name':'EXAMPLE A','shipType':49,'latitude':60.0,
             'longitude':10.0,'speedOverGround':3.1,'msgtime':'2026-11-04T13:47:00Z'},
        ]
        recent, rows = run.parse_barentswatch_positions(items)
        self.assertEqual(len(recent), 3)
        self.assertEqual(len(rows), 2)
        self.assertEqual(recent[2]['updateMode'], 'snapshot')
        self.assertEqual({v['kind'] for v in recent}, {'vessel'})
        self.assertEqual(rows[0][4], 3.1)
        self.assertEqual(recent[0]['course'],123.4)
        self.assertIsNone(recent[0]['heading'])

    def test_token_request_encoded_and_cached(self):
        class Response(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): return False
        requests = []
        def urlopen(req, timeout):
            requests.append(req)
            return Response(json.dumps({'access_token':'test-token','expires_in':3600}).encode())
        old = dict(run.BARENTSWATCH_TOKEN)
        run.BARENTSWATCH_TOKEN.update(value=None, expires=0)
        try:
            with patch.dict(run.os.environ, {
                'BARENTSWATCH_CLIENT_ID':'me@example.com:WhaleSpotter',
                'BARENTSWATCH_CLIENT_SECRET':'strong & local secret'
            }), patch.object(run.urllib.request, 'urlopen', side_effect=urlopen):
                self.assertEqual(run.barentswatch_token(), 'test-token')
                self.assertEqual(run.barentswatch_token(), 'test-token')
            self.assertEqual(len(requests), 1)
            body = requests[0].data.decode()
            self.assertIn('scope=ais', body)
            self.assertIn('client_id=me%40example.com%3AWhaleSpotter', body)
            self.assertIn('client_secret=strong+%26+local+secret', body)
        finally:
            run.BARENTSWATCH_TOKEN.update(old)

    def test_background_snapshot_preserves_original_regional_request(self):
        item = {'mmsi':990000101,'name':'TEST','latitude':70.09,'longitude':21.34,
                'msgtime':datetime.now(timezone.utc).isoformat()}
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(run,'DB',Path(folder)/'positions.sqlite3'), \
             patch.object(run,'LIVE_STREAM',None),patch.object(run,'LAST_PAYLOAD',None), \
             patch.object(run,'LAST_REQUEST',0),patch.object(run,'AIS_COOLDOWN_UNTIL',0), \
             patch.object(run,'FEED_STATUS',dict(run.FEED_STATUS)), \
             patch.object(run,'barentswatch_configured',return_value=True), \
             patch.object(run,'fetch_barentswatch',return_value=[item]) as fetch, \
             patch.object(run,'schedule_live_maintenance'):
            result = run.load_live()
            fetch.assert_called_once_with(nationwide=False)
            self.assertEqual(result['total'],1)
            self.assertEqual(result['coverage']['snapshotScope'],'northern-study-area')
            self.assertIsNone(result['coverage']['streamBounds'])

    def test_fallback_is_labeled(self):
        old_db, old_payload, old_last = run.DB, run.LAST_PAYLOAD, run.LAST_REQUEST
        fake = {'type':'FeatureCollection','features': [{
            'geometry': {'coordinates':[21.34,70.09]},
            'properties':{'mmsi':990000101,'ship_name':'EXAMPLE A',
                          'ship_type':49,'length':26,'speed':3.1,
                          'date_time_utc':'2026-11-04T13:46:00Z'}
        }]}
        try:
            with tempfile.TemporaryDirectory() as folder:
                run.DB = Path(folder)/'positions.sqlite3'
                run.LAST_PAYLOAD = None
                with patch.dict(run.os.environ, {
                    'BARENTSWATCH_CLIENT_ID':'configured',
                    'BARENTSWATCH_CLIENT_SECRET':'secret',
                }), patch.object(run,'fetch_barentswatch',side_effect=OSError('unavailable')), patch.object(run,'fetch_kystverket',return_value=fake), patch.object(run,'schedule_live_maintenance') as deferred, patch.object(run,'store_priority_snapshot',side_effect=AssertionError('Inference blocked live AIS')):
                    result = run.load_live()
                deferred.assert_called_once()
                self.assertEqual(result['source'], 'Kystverket AIS')
                self.assertIn('unavailable', result['fallbackError'])
        finally:
            run.DB, run.LAST_PAYLOAD, run.LAST_REQUEST = old_db, old_payload, old_last


if __name__ == '__main__':
    unittest.main()
