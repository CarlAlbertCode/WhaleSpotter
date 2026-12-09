import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run


def feature(mmsi, name, ship_type, lat, lon, speed=3.5, length=25, time='2026-11-04T12:00:00Z'):
    return {'type': 'Feature', 'geometry': {'type': 'LineString', 'coordinates': [[lon, lat], [lon, lat]]},
            'properties': {'mmsi': mmsi, 'ship_name': name, 'ship_type': ship_type, 'speed': speed,
                           'length': length, 'date_time_utc': time}}


class DiscoveryTest(unittest.TestCase):
    def test_all_vessel_classes_are_stored(self):
        sample = {'features': [feature(990000101, 'EXAMPLE A', 49, 70.08, 21.35),
                               feature(257888001, 'UNKNOWN TOUR', 60, 70.08, 21.36),
                               feature(257888002, 'FISHING', 30, 70.07, 21.4),
                               feature(257888003, 'CARGO', 70+20, 70.07, 21.4),
                               feature(257888004, 'OFF REGION', 60, 64, 10)]}
        vessels, records = run.parse_live_features(sample, run.fleet(), set())
        self.assertEqual(len(vessels), 5)
        self.assertEqual({x['kind'] for x in vessels}, {'vessel'})
        self.assertEqual(len(records), 4)

    def test_candidate_is_not_whale_evidence(self):
        mmsi=257888001
        with tempfile.TemporaryDirectory() as folder:
            old_db=run.DB
            run.DB=Path(folder)/'positions.sqlite3'
            try:
                now=datetime.now(timezone.utc)-timedelta(minutes=15)
                rows=[]
                for i in range(12):
                    ts=(now+timedelta(minutes=i)).isoformat().replace('+00:00','Z')
                    rows.append((mmsi,ts,70.09,21.33+i*.00005,3.3,'UNKNOWN TOUR','candidate','Test'))
                run.store(rows)
                with run.connect() as con:
                    con.execute('INSERT INTO vessel_meta VALUES(?,?,?,?,?)', (mmsi,60,25,'UNKNOWN TOUR',rows[-1][1]))
                self.assertTrue(run.query_analysis('1')['events'])
                items=run.get_candidates()
                self.assertEqual(items[0]['mmsi'],mmsi)
                self.assertGreaterEqual(items[0]['candidateScore'],40)
            finally:
                run.DB=old_db

    def test_explicit_exclusion_overrides_candidate(self):
        v={'mmsi':257888001,'name':'ARCTIC TEST','lat':70.08,'lon':21.33,'speed':2,'ship_type':60,'length':26}
        score,reasons=run.candidate_score(v,20)
        self.assertGreater(score,50)
        with patch.object(run,'excluded',return_value={257888001}):
            score,reasons=run.candidate_score(v,20)
            self.assertEqual(score,0)

    def test_track_retains_timestamp_and_speed(self):
        with tempfile.TemporaryDirectory() as folder:
            old_db=run.DB
            run.DB=Path(folder)/'positions.sqlite3'
            try:
                now=datetime.now(timezone.utc)
                ts=(now-timedelta(hours=2)).isoformat().replace('+00:00','Z')
                run.store([(990000101,ts,70.09,21.35,2.7,'EXAMPLE A','whale','Test')])
                pts=run.get_track(990000101,48)
                self.assertEqual(len(pts),1)
                self.assertEqual(pts[0]['speed'],2.7)
                self.assertEqual(run.get_track(990000101,1),[])
            finally:
                run.DB=old_db

if __name__ == '__main__':
    unittest.main()
