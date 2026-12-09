import gzip
import io
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import run


class LivePresenceTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.patch = patch.object(run, 'DB', Path(self.folder.name)/'ais.sqlite3')
        self.patch.start()
        self.now = datetime.now(timezone.utc).replace(microsecond=0)

    def tearDown(self):
        self.patch.stop()
        self.folder.cleanup()

    def vessel(self, mmsi=257000001, minutes=1, **changes):
        return dict({'mmsi':mmsi, 'name':'Test boat', 'lat':70.071, 'lon':21.94,
                     'speed':3.5, 'ts':run.timestamp((self.now-timedelta(minutes=minutes)).isoformat()),
                     'course':85., 'heading':90., 'kind':'vessel', 'ship_type':0, 'length':None}, **changes)

    def feature(self, **changes):
        v = self.vessel(**changes)
        return {'geometry':{'coordinates':[v['lon'],v['lat']]}, 'properties':{
            'mmsi':v['mmsi'], 'ship_name':v['name'], 'speed':v['speed'],
            'cog':v['course'], 'true_heading':v['heading'], 'date_time_utc':v['ts']}}

    def test_nationwide_display_keeps_history_regional_without_loading_habitat(self):
        coords = [(70.071,21.94), (70.23,22.356), (69.653,18.973), (70.2422,22.3494),
                  (60.39,5.32), (59.90,10.75), (69.73,30.04), (78.22,15.65)]
        features = [self.feature(mmsi=257000001+i,lat=lat,lon=lon) for i,(lat,lon) in enumerate(coords)]
        features += [self.feature(lat=float('nan')),self.feature(lon=float('inf')),
                     self.feature(lat=90.1),self.feature(lon=-180.1)]
        with patch('habitat.nearest_cell', side_effect=AssertionError('AIS must not load habitat')):
            vessels, rows = run.parse_live_features({'features':features}, {}, {257000001})
        self.assertEqual(len(vessels), len(coords))
        self.assertEqual(len(rows), 4)
        self.assertEqual({v['updateMode'] for v in vessels}, {'snapshot'})
        self.assertTrue(run.near_harbor(vessels[2]['lat'],vessels[2]['lon']))

    def test_cache_preserves_absent_boats_newest_position_direction_and_source(self):
        first = self.vessel()
        second = self.vessel(mmsi=257000002,minutes=20,lat=60.39,lon=5.32)
        run.cache_live_positions([first, second], 'Kystverket AIS', self.now)
        older = self.vessel(minutes=5, lon=20., heading=None)
        run.cache_live_positions([older], 'BarentsWatch AIS', self.now)
        with patch.object(run,'LAST_PAYLOAD',None):
            by_id = {v['mmsi']:v for v in run.saved_live()['vessels']}
        self.assertEqual(len(by_id), 2)
        self.assertEqual(by_id[first['mmsi']]['lon'], first['lon'])
        self.assertEqual(by_id[first['mmsi']]['heading'], 90.)
        self.assertEqual(by_id[first['mmsi']]['source'], 'Kystverket AIS')
        self.assertEqual(by_id[second['mmsi']]['ageMinutes'], 20)
        self.assertEqual(by_id[second['mmsi']]['updateMode'], 'snapshot')
        with run.connect() as con:
            self.assertEqual(con.execute('SELECT COUNT(*) FROM positions').fetchone()[0], 0)

    def test_cache_expires_by_report_time_and_rejects_future_timestamps(self):
        run.cache_live_positions([self.vessel(), self.vessel(mmsi=257000002,minutes=1441),
                                  self.vessel(mmsi=257000003,minutes=-20)], 'Kystverket AIS', self.now)
        self.assertEqual(len(run.recent_live_positions(self.now)),1)
        self.assertEqual(run.recent_live_positions(self.now+timedelta(hours=24)),[])

    def test_upgrade_uses_recent_live_positions_only_and_keeps_heading(self):
        current = self.vessel()
        old = self.vessel(mmsi=257000002,minutes=1441)
        imported = self.vessel(mmsi=257000003)
        for v,source in [(current,'Kystverket AIS'),(old,'Kystverket AIS'),(imported,'CSV import')]:
            run.store([(v['mmsi'],v['ts'],v['lat'],v['lon'],v['speed'],v['name'],v['kind'],source)])
        run.cache_live_positions([current], 'Kystverket AIS', self.now)
        result = run.recent_live_positions(self.now)
        self.assertEqual(len(result),1)
        self.assertEqual(result[0]['heading'],90.)

    def test_poll_merges_reports_without_manufacturing_training_samples(self):
        f1, f2 = self.feature(), self.feature(mmsi=257000002,minutes=15)
        with patch.object(run,'LAST_PAYLOAD',None),patch.object(run,'LAST_REQUEST',0), \
             patch.object(run,'AIS_COOLDOWN_UNTIL',0),patch.object(run,'FEED_STATUS',dict(run.FEED_STATUS)), \
             patch.object(run,'barentswatch_configured',return_value=False), \
             patch.object(run.time,'monotonic',return_value=1000), \
             patch.object(run,'schedule_live_maintenance'), \
             patch.object(run,'fetch_kystverket',side_effect=[{'features':[f1,f2,f1]},{'features':[f1]}]) as fetch:
            first = run.load_live()
            self.assertEqual(first['total'],2)
            run.LAST_REQUEST = 0
            second = run.load_live()
            self.assertEqual(second['total'],2)
            self.assertEqual(second['added'],0)
            run.load_live()
            self.assertEqual(fetch.call_count,2)
        with run.connect() as con:
            self.assertEqual(con.execute('SELECT COUNT(*) FROM positions').fetchone()[0],2)

    def test_public_snapshot_without_regional_boats_is_valid_and_display_only(self):
        feature = self.feature(lat=60.39,lon=5.32)
        with patch.object(run,'LAST_PAYLOAD',None),patch.object(run,'LAST_REQUEST',0), \
             patch.object(run,'LIVE_STREAM',None),patch.object(run,'AIS_COOLDOWN_UNTIL',0), \
             patch.object(run,'FEED_STATUS',dict(run.FEED_STATUS)), \
             patch.object(run,'barentswatch_configured',return_value=False), \
             patch.object(run,'schedule_live_maintenance'), \
             patch.object(run,'fetch_kystverket',return_value={'features':[feature]}) as fetch:
            result = run.load_live()
            self.assertEqual(result['total'],1)
            self.assertEqual(result['added'],0)
            self.assertEqual(result['vessels'][0]['updateMode'],'snapshot')
            self.assertEqual(result['coverage']['snapshotScope'],'norway-open-ais')
            self.assertEqual(result['coverage']['snapshotIntervalSeconds'],run.LIVE_POLL_SECONDS)
            self.assertIsNone(result['coverage']['streamBounds'])
            self.assertEqual(result['coverage']['snapshotAt'],result['captured'])
            run.load_live()
            fetch.assert_called_once()
        with run.connect() as con:
            self.assertEqual(con.execute('SELECT COUNT(*) FROM positions').fetchone()[0],0)
        self.assertEqual(run.saved_live()['total'],1)
        self.assertIsNone(run.saved_live()['coverage']['snapshotScope'])

    def test_public_request_asks_for_twenty_minutes_and_decodes_gzip(self):
        class Response(io.BytesIO):
            headers = {'Content-Encoding':'gzip'}
        payload = {'features':[self.feature()]}
        with patch.object(run.urllib.request,'urlopen',return_value=Response(gzip.compress(json.dumps(payload).encode()))) as call:
            self.assertEqual(run.fetch_kystverket(),payload)
        req = call.call_args.args[0]
        since = datetime.fromisoformat(parse_qs(urlparse(req.full_url).query)['timeStamp'][0].replace('Z','+00:00'))
        self.assertAlmostEqual((self.now-since).total_seconds(),1200,delta=3)
        self.assertEqual(req.get_header('Accept-encoding'),'gzip')

    def test_non_finite_speed_is_not_exposed_to_json(self):
        vessels,_ = run.parse_live_features({'features':[self.feature(speed=float('nan'))]})
        self.assertIsNone(vessels[0]['speed'])


if __name__ == '__main__':
    unittest.main()
