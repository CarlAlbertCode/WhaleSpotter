import gzip
import io
import sys
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run


class AISPipelineTest(unittest.TestCase):
    def test_historical_replay_consensus(self):
        events = [{'mmsi':990000100+i, 'vessel':f'Example {i+1}', 'day':'2025-11-04',
                   'time':f'10:{i*5:02}', 'lat':70.08, 'lon':21.30+i*.001,
                   'minutes':30, 'speed':2, 'radiusKm':.2} for i in range(3)]
        zones = run.cluster_events(events)
        self.assertTrue(any(z['vessels']>=2 and z['consensus'] and z['level']=='high' for z in zones))
        self.assertTrue(all(z['evidenceType'].startswith('Vessel behaviour') for z in zones))

    def test_detects_slow_at_sea_not_in_port(self):
        base=datetime(2026,11,4,7,0,tzinfo=timezone.utc)
        points=[]
        for vessel,lon in [(990000101,21.341),(990000102,21.348)]:
            for i in range(17):
                d=base+timedelta(minutes=i)
                sog=12 if i<3 or i>13 else 3.1
                points.append((vessel,d.isoformat().replace('+00:00','Z'),70.09+.0001*i,lon+.00005*i,sog,'EXAMPLE A' if vessel==990000101 else 'EXAMPLE B'))
        for i in range(17):
            d=base+timedelta(minutes=i)
            points.append((990000103,d.isoformat().replace('+00:00','Z'),69.653,18.973,0,'PORT BOAT'))
        events=run.events_from_points(points,None)
        self.assertEqual({e['vessel'] for e in events},{'EXAMPLE A','EXAMPLE B'})
        self.assertTrue(all(e['transit'] for e in events))
        zones=run.cluster_events(events)
        self.assertEqual(len(zones),1)
        self.assertTrue(zones[0]['consensus'])

    def test_fishing_vessel_correlation_requires_time_and_distance(self):
        original_db=run.DB
        try:
            with tempfile.TemporaryDirectory() as folder:
                run.DB=Path(folder)/'positions.sqlite3'
                base=datetime(2026,11,4,8,0,tzinfo=timezone.utc)
                rows=[]
                for i in range(16):
                    ts=(base+timedelta(minutes=i)).isoformat().replace('+00:00','Z')
                    rows.append((990000101,ts,70.089,21.35+i*.00005,3.0,'EXAMPLE A','whale','Test'))
                rows.append((990000104,(base+timedelta(minutes=7)).isoformat().replace('+00:00','Z'),
                             70.091,21.352,2.0,'FISHING TEST','fishing','Test'))
                rows.append((990000105,(base+timedelta(hours=4)).isoformat().replace('+00:00','Z'),
                             70.091,21.352,2.0,'FAR TIME','fishing','Test'))
                rows.append((990000106,(base+timedelta(minutes=7)).isoformat().replace('+00:00','Z'),
                             70.3,22.3,2.0,'FAR LOCATION','fishing','Test'))
                run.store(rows)
                result=run.query_analysis('all')
                self.assertEqual(len(result['events']),1)
                self.assertEqual(result['events'][0]['fishingNearbyIds'],[])
                self.assertEqual(result['zones'][0]['fishingNearby'],0)
        finally:
            run.DB=original_db

    def test_nonoverlapping_boats_are_not_consensus(self):
        events=[{'day':'2025-11-04','time':'08:00','mmsi':990000101,'vessel':'EXAMPLE A','minutes':30,
                 'lat':70.08,'lon':21.3,'speed':3,'radiusKm':.1},
                {'day':'2025-11-04','time':'14:00','mmsi':990000102,'vessel':'EXAMPLE B','minutes':30,
                 'lat':70.081,'lon':21.301,'speed':3,'radiusKm':.1}]
        zones=run.cluster_events(events)
        self.assertEqual(len(zones),1)
        self.assertFalse(zones[0]['consensus'])
        self.assertNotEqual(zones[0]['level'],'high')

    def test_csv_aliases_and_utc(self):
        record=run.normalize({'MMSI':'990000101','timestamp':'2026-11-04T10:05:00Z','lat':'70.08','lon':'21.30','SOG':'4.4'})
        self.assertEqual(record[:2],(990000101,'2026-11-04T10:05:00Z'))
        self.assertEqual(record[6],'vessel')
        self.assertEqual(record[4],4.4)
        self.assertIsNone(run.normalize({'MMSI':'990000101','timestamp':'bad','lat':'70','lon':'21'}))

if __name__=='__main__':unittest.main()


class AISImportTest(unittest.TestCase):
    csv = b'MMSI,timestamp,lat,lon,SOG\n990000101,2026-11-04T10:05:00Z,70.08,21.30,4.4\n'

    def make_archive(self, entries):
        output = io.BytesIO()
        with zipfile.ZipFile(output, 'w') as archive:
            for name, contents in entries:
                archive.writestr(name, contents)
        return output.getvalue()

    def test_mixed_csv_and_gzip_import(self):
        contents = self.make_archive([('part1.csv', self.csv), ('part2.CSV.GZ', gzip.compress(self.csv))])
        with patch.object(run, 'fleet', return_value={}), patch.object(run, 'store', return_value=1) as store:
            self.assertEqual(run.import_ais(contents, 'test.zip'),
                             {'added':1, 'parsed':2, 'valid':2, 'files':2})
            store.assert_called_once()

    def test_rejected_import_does_not_save_partial_archive(self):
        contents = self.make_archive([('part1.csv', self.csv), ('part2.csv', self.csv)])
        with patch.object(run, 'fleet', return_value={}), patch.object(run, 'IMPORT_ROW_LIMIT', 1), \
                patch.object(run, 'store') as store:
            with self.assertRaisesRegex(ValueError, 'Too many AIS positions'):
                run.import_ais(contents, 'test.zip')
            store.assert_not_called()

    def test_gzip_import_has_expanded_size_limit(self):
        contents = gzip.compress(self.csv * 8)
        with patch.object(run, 'fleet', return_value={}), patch.object(run, 'IMPORT_LIMIT', len(self.csv) * 2), \
                patch.object(run, 'store') as store:
            with self.assertRaisesRegex(ValueError, 'Expanded file limit'):
                run.import_ais(contents, 'test.csv.gz')
            store.assert_not_called()


if __name__ == '__main__':
    unittest.main()
