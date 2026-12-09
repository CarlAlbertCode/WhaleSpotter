import copy
import json
import math
import sys
import tempfile
import unittest
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import environment
import habitat_transfer
import herring
import norway_forecast as forecast
import norway_terrain


NOW = datetime(2026, 11, 13, 12, tzinfo=timezone.utc)


def pack(keys=((0, 0), (0, 1), (0, 2)), north=61., west=5., dy=.004, dx=.008):
    grid = dict(north=north, west=west, dy=dy, dx=dx,
                height=max(y for y, _ in keys) + 1, width=max(x for _, x in keys) + 1)
    bounds = [west, north-grid['height']*dy, west+grid['width']*dx, north]
    return dict(grid=grid, bounds=bounds, gridSignature=repr((grid, keys)), status='available',
                source={'name': 'generated test terrain'},
                cells=[[y, x, 100., 20., 40., .8] for y, x in keys])


def report(value, key=(0, 0), age=0, species='orca'):
    lat, lon = forecast.coordinate(value['grid'], key)
    return dict(lat=lat, lon=lon, time=(NOW-timedelta(hours=age)).isoformat(), species=species)


def boat(value, key=(0, 0), age=0, mmsi='TEST-1'):
    lat, lon = forecast.coordinate(value['grid'], key)
    at = NOW-timedelta(hours=age)
    return dict(lat=lat, lon=lon, day=at.date().isoformat(), time=at.strftime('%H:%M'),
                mmsi=mmsi, encounterProxy=True)


class NorwayForecastTest(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        folder = self.stack.enter_context(tempfile.TemporaryDirectory(prefix='whale-forecast-test-'))
        self.pack = pack()
        self.reports = []
        self.fields = {}
        self.catch_records = []
        self.catch_areas = {}
        self.artifact = {}
        self.run = SimpleNamespace(read_sightings=lambda: copy.deepcopy(self.reports),
                                   near_harbor=Mock(return_value=False),
                                   in_tromso_exclusion=Mock(return_value=False))
        self.habitat = SimpleNamespace(DATA=Path(folder), science_context=Mock(return_value=None),
                                      nearest_cell=Mock(return_value=None), cells_by_key=Mock(return_value={}),
                                      grid=Mock(return_value=dict(north=71.2, west=15.5, dy=.004, dx=.012)))
        self.terrain = SimpleNamespace(terrain=Mock(side_effect=lambda *a, **k: copy.deepcopy(self.pack)))
        self.physical = SimpleNamespace(fields_for_pack=Mock(side_effect=lambda *a, **k: {
            'cells': copy.deepcopy(self.fields), 'status': {'state': 'available' if self.fields else 'unavailable'}}))
        self.stack.enter_context(patch.dict(sys.modules, {
            'run': self.run,
            'habitat': self.habitat,
            'norway_terrain': self.terrain,
            'norway_environment': self.physical,
            'environment_learning': SimpleNamespace(past_conditions=Mock(return_value=None), active_model=Mock(return_value=None),
                                                   solar_elevation=lambda *a: 0.),
            'wave_physics': SimpleNamespace(fields_at=Mock(return_value={}), at_cell=Mock(return_value=None)),
            'fishing_activity': SimpleNamespace(support=Mock(return_value={}), status=Mock(return_value={'status': 'absent'})),
        }))
        self.stack.enter_context(patch.object(environment, 'water_fields', return_value={}))
        self.stack.enter_context(patch.object(habitat_transfer, 'artifact', side_effect=lambda: self.artifact))
        self.stack.enter_context(patch.object(herring, 'active_records', side_effect=lambda *a: self.catch_records))
        self.stack.enter_context(patch.object(herring, 'areas', side_effect=lambda: self.catch_areas))
        self.stack.enter_context(patch.object(herring, 'summary', return_value={'source': 'generated test catches'}))
        self.stack.enter_context(patch('urllib.request.urlopen', side_effect=AssertionError('Network forbidden in forecast tests')))
        forecast._PREY.clear()
        forecast._RESULTS.clear()
        self.addCleanup(forecast._PREY.clear)
        self.addCleanup(forecast._RESULTS.clear)

    def calculate(self, events=(), horizon=0, species='both'):
        return forecast.forecast(self.pack['bounds'], [], events, NOW, horizon, species)

    def prey(self, horizon=0):
        return forecast.prey(self.pack, NOW, horizon, 'both', lambda at: self.fields, lambda *a: None)[0]

    def catch(self, key=(0, 0), age=1):
        lat, lon = forecast.coordinate(self.pack['grid'], key)
        dy, dx = self.pack['grid']['dy']/3, self.pack['grid']['dx']/3
        self.catch_areas = {'generated': {
            'bounds': [lat-dy, lon-dx, lat+dy, lon+dx], 'seaCells': 0,
            'polygon': [[lat-dy, lon-dx], [lat-dy, lon+dx], [lat+dy, lon+dx], [lat+dy, lon-dx]],
        }}
        self.catch_records = [(dict(area='generated', vessel='TEST-1', reportedAt=(NOW-timedelta(hours=age)).isoformat()), age)]

    def test_bounds_reject_nonfinite_or_reversed_extents(self):
        self.assertIsNone(forecast.parse_bounds({}))
        self.assertEqual(forecast.parse_bounds({'bounds': ['4,57.5,32,72']}), (4., 57.5, 32., 72.))
        for value in ('4,57,3,72', '4,nan,32,72', '4,57,32', '4,57,32,90'):
            with self.assertRaises(ValueError):
                forecast.parse_bounds({'bounds': [value]})

    def test_water_routes_do_not_cross_land_or_diagonal_corners(self):
        grid = self.pack['grid']
        disconnected = {(0, 0), (0, 2), (1, 1)}
        self.assertEqual(forecast.water_distances(grid, disconnected, (0, 0), 100), {(0, 0): 0.})
        connected = disconnected | {(0, 1), (1, 0)}
        self.assertIn((1, 1), forecast.water_distances(grid, connected, (0, 0), 100))

    def test_report_support_stays_on_connected_water(self):
        self.pack = pack(keys=((0, 0), (0, 2), (1, 1)))
        reports, _ = forecast.observations(self.pack, [report(self.pack)], [], NOW, 24, 'both')
        self.assertEqual(set(reports), {(0, 0)})

    def test_report_decay_future_time_species_and_duplicates(self):
        observation = report(self.pack)
        fresh, _ = forecast.observations(self.pack, [observation], [], NOW, 0, 'both')
        duplicate, _ = forecast.observations(self.pack, [observation]*100, [], NOW, 0, 'both')
        older, _ = forecast.observations(self.pack, [report(self.pack, age=10)], [], NOW, 0, 'both')
        future, _ = forecast.observations(self.pack, [observation], [], NOW, 10, 'both')
        self.assertEqual(fresh, duplicate)
        self.assertAlmostEqual(older[(0, 0)][0], fresh[(0, 0)][0]/2)
        self.assertAlmostEqual(future[(0, 0)][0], fresh[(0, 0)][0]/2)
        for observation in (report(self.pack, age=-1), report(self.pack, age=49), report(self.pack, species='humpback')):
            filtered, _ = forecast.observations(self.pack, [observation], [], NOW, 0, 'orca')
            self.assertEqual(filtered, {})

    def test_duplicate_vessel_pings_do_not_inflate_group_support(self):
        event = boat(self.pack)
        _, single = forecast.observations(self.pack, [], [event], NOW, 0, 'both')
        _, duplicated = forecast.observations(self.pack, [], [event]*100, NOW, 0, 'both')
        _, many = forecast.observations(self.pack, [], [boat(self.pack, mmsi=str(i)) for i in range(100)], NOW, 0, 'both')
        self.assertEqual(single, duplicated)
        self.assertEqual(single[(0, 0)][1], 1)
        self.assertAlmostEqual(many[(0, 0)][0], 1.)
        self.assertTrue(all(0 <= row[0] <= 1 for row in many.values()))

    def test_only_latest_eligible_vessel_event_is_used(self):
        self.pack = pack(keys=((0, 0), (0, 2)))
        _, values = forecast.observations(self.pack, [], [boat(self.pack, age=1), boat(self.pack, key=(0, 2))], NOW, 0, 'both')
        self.assertEqual(set(values), {(0, 2)})
        self.run.near_harbor.return_value = True
        self.assertEqual(forecast.observations(self.pack, [], [boat(self.pack)], NOW, 0, 'both')[1], {})

    def test_graph_uses_actual_grid_scale_and_preserves_land_barriers(self):
        value = pack(keys=((0, 3), (0, 4), (2, 0)), dy=.009, dx=.021)
        grid = value['grid']
        nodes, index = herring.make_graph(value['cells'], lambda c: forecast.coordinate(grid, c), grid=grid)
        first = nodes[index[(0, 3)]]
        latitude = forecast.coordinate(grid, (0, 3))[0]
        expected_area = grid['dy']*111200*grid['dx']*111200*math.cos(math.radians(latitude))
        self.assertAlmostEqual(first['area'], expected_area)
        self.assertAlmostEqual(first['edgeWidths'][index[(0, 4)]], grid['dy']*111200)
        self.assertEqual(nodes[index[(2, 0)]]['edges'], [])

    def test_catches_outside_legacy_domain_reinforce_only_connected_water(self):
        self.pack = pack(keys=((0, 0), (0, 2)))
        self.catch()
        initial = self.prey()
        later = self.prey(24)
        self.assertGreater(initial[(0, 0)][1], 0)
        self.assertAlmostEqual(later[(0, 0)][1], initial[(0, 0)][1]*2**(-24/48), places=6)
        self.assertEqual(later[(0, 2)][1], 0.)

    def test_duplicate_catch_lines_do_not_inflate_prey_support(self):
        self.pack = pack(keys=((0, 0),))
        self.catch()
        initial = self.prey()
        self.catch_records *= 100
        forecast._PREY.clear()
        self.assertEqual(initial, self.prey())

    def test_missing_sources_produce_explicit_unknowns_without_invented_evidence(self):
        result = self.calculate(horizon=24)
        self.assertEqual(result['coverage']['state'], 'limited')
        self.assertEqual(result['coverage']['oceanFraction'], 0.)
        self.assertFalse(result['probability'])
        self.assertFalse(result['transferValidated'])
        self.assertFalse(result['environmentSummary']['physicalAvailable'])
        for row in result['cells']:
            self.assertEqual(row[2], 0.)
            self.assertEqual(row[12], -1)
            self.assertIsNone(row[13])
            self.assertEqual(row[16], -1)
            self.assertEqual(row[18], 0)
        json.dumps(result, allow_nan=False)

    def test_missing_terrain_returns_unavailable_without_environment_request(self):
        self.pack['cells'] = []
        self.pack['status'] = 'unavailable'
        self.pack['reason'] = 'generated source failure'
        result = self.calculate()
        self.assertEqual(result['cells'], [])
        self.assertEqual(result['coverage']['state'], 'unavailable')
        self.physical.fields_for_pack.assert_not_called()

    def test_southern_reports_reinforce_score_without_sailing_cutoff(self):
        before = self.calculate()
        self.reports = [report(self.pack)]
        after = self.calculate()
        self.assertFalse(after['coverage']['travelLimit'])
        self.assertEqual(len(after['cells']), len(self.pack['cells']))
        self.assertGreater(after['cells'][0][2], before['cells'][0][2])
        self.assertGreater(after['cells'][0][8], 0.)
        self.assertIsNotNone(after['cells'][0][11])

    def test_evidence_columns_reconcile_to_score_and_preserve_missingness(self):
        self.reports = [report(self.pack)]
        self.fields = {tuple(c[:2]): {'temperature': 7., 'salinity': 33., 'currentEast': .1,
                                    'currentNorth': 0., 'waveHeight': 3., 'wavePeriod': 5.,
                                    'waveEstimated': True} for c in self.pack['cells']}
        result = self.calculate([boat(self.pack)])
        self.assertEqual(len(result['evidenceFields']), len(result['evidenceColumns']))
        for row in result['cells']:
            self.assertAlmostEqual(row[2], sum(row[i] for i in result['evidenceColumns']), delta=.1)
            self.assertLessEqual(row[2], 100.)
            self.assertGreaterEqual(row[2], 0.)
            self.assertLessEqual(row[9], 0.)
            self.assertEqual(row[12], 1)
            self.assertEqual(row[13], 3.)
        json.dumps(result, allow_nan=False)

    def test_partial_coastal_terrain_does_not_abort_report_forecast(self):
        grid = dict(north=61., west=5., dy=.004, dx=.008, height=3, width=3)
        spec = dict(grid=grid, bounds=[5., 60.988, 5.024, 61.], gridSignature='generated partial coast', sampleSpacingM=450)
        self.pack = norway_terrain._result(spec, [-100., 1., 1., 1., 1., 1., 1., 1., -200.], status='available')
        self.reports = [report(self.pack)]
        result = self.calculate()
        self.assertEqual(len(result['cells']), 2)
        self.assertGreater(result['cells'][0][8], 0.)
        self.assertEqual(result['cells'][1][8], 0.)
        self.assertTrue(all(math.isfinite(row[2]) for row in result['cells']))
        json.dumps(result, allow_nan=False)

    def test_legacy_validated_model_is_not_applied_to_coarse_national_terrain(self):
        self.pack['descriptorCompatible'] = False
        self.artifact = {'evaluation': {'validated': True}, 'generatedAt': NOW.isoformat(), 'model': {'generated': True},
                         'prototypes': [{'terrain': [100., 40., 20., .8]}]}
        with patch.object(habitat_transfer, 'predict', side_effect=AssertionError('Legacy model used outside its terrain domain')):
            result = self.calculate()
        self.assertFalse(result['transferValidated'])
        self.assertTrue(result['localTransferValidated'])
        for row in result['cells']:
            self.assertEqual(row[6], 0.)
            self.assertLessEqual(row[3], 30*.5*.25)

    def test_corrected_vessel_position_invalidates_forecast_result(self):
        self.pack = pack(keys=((0, 0), (0, 2)))
        original = self.calculate([boat(self.pack)])
        corrected = self.calculate([boat(self.pack, key=(0, 2))])
        self.assertGreater(original['cells'][0][7], 0.)
        self.assertEqual(original['cells'][1][7], 0.)
        self.assertEqual(corrected['cells'][0][7], 0.)
        self.assertGreater(corrected['cells'][1][7], 0.)


if __name__ == '__main__':
    unittest.main()
