import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run


class ReportTest(unittest.TestCase):
    def test_retry_does_not_duplicate_a_report(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
                run, 'SIGHTINGS_FILE', Path(directory) / 'sightings.json'):
            report = {'lat': 70.1, 'lon': 21.3, 'species': 'Orca',
                      'requestId': 'report-0000000001'}
            first = run.save_report('whale', report)
            second = run.save_report('whale', report)
            self.assertFalse(first['duplicate'])
            self.assertTrue(second['duplicate'])
            self.assertEqual(first['sighting'], second['sighting'])
            self.assertEqual(len(run.read_sightings()), 1)

    def test_concurrent_reports_are_all_saved(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
                run, 'PREY_FILE', Path(directory) / 'prey.json'):
            reports = [{'lat': 70.1, 'lon': 21.3,
                        'requestId': f'report-{i:010d}'} for i in range(20)]
            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(lambda item: run.save_report('herring', item), reports))
            self.assertEqual(len(run.read_prey()), 20)

    def test_norway_reports_outside_legacy_training_region_are_retained(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
                run, 'SIGHTINGS_FILE', Path(directory) / 'sightings.json'):
            coords = [(70.1,21.3),(60.39,5.32),(69.73,30.04),(78.22,15.65)]
            for i,(lat,lon) in enumerate(coords):
                report = {'lat':lat,'lon':lon,'species':'Orca','requestId':f'outside-report-{i:04d}'}
                self.assertFalse(run.save_report('whale',report)['duplicate'])
                self.assertTrue(run.save_report('whale',report)['duplicate'])
            self.assertEqual([(r['lat'],r['lon']) for r in run.read_sightings()],coords)
            self.assertTrue(run.sea_point(*coords[0]))
            self.assertTrue(all(not run.sea_point(*point) for point in coords[1:]))

    def test_invalid_coordinates_cannot_change_saved_reports(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
                run, 'SIGHTINGS_FILE', Path(directory) / 'sightings.json'):
            run.save_report('whale',{'lat':60.39,'lon':5.32,'species':'Orca'})
            previous = run.SIGHTINGS_FILE.read_bytes()
            for lat,lon in [(float('nan'),5.32),(60.39,float('inf')),(90.1,5.32),(60.39,-180.1)]:
                with self.assertRaises(ValueError):
                    run.save_report('whale',{'lat':lat,'lon':lon,'species':'Orca'})
            self.assertEqual(run.SIGHTINGS_FILE.read_bytes(),previous)


if __name__ == '__main__':
    unittest.main()
