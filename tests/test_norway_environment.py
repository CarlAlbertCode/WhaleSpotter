import base64
import json
import math
import re
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import grid_store
import norway_environment as env


NOW = datetime(2026, 11, 13, 12, tzinfo=timezone.utc)
PROJECTION = {'semi_major_axis': 6378137., 'semi_minor_axis': 6356752.3142,
              'standard_parallel': 60., 'latitude_of_projection_origin': 90.,
              'straight_vertical_longitude_from_pole': 70.,
              'false_easting': 3369600., 'false_northing': 1844800.}


def metadata():
    result = {'schema': env.SCHEMA, 'source': env.SOURCE, 'projection': PROJECTION,
              'width': 2747, 'height': 1148, 'xOrigin': 0., 'yOrigin': 0.,
              'xStep': 800., 'yStep': 800., 'timeStart': 100,
              'times': [(NOW + timedelta(hours=h)).timestamp() for h in range(-24, 49)],
              'retrievedAt': NOW.isoformat(),
              'packing': {name: [1., 0., -32767.] for name in env._VARIABLES}}
    result['signature'] = env._digest({k: result[k] for k in
        ('schema', 'source', 'projection', 'width', 'height', 'xOrigin', 'xStep', 'yOrigin', 'yStep')})
    return result


def bits(values):
    result = bytearray(math.ceil(len(values) / 8))
    for i, value in enumerate(values):
        if value:
            result[i // 8] |= 1 << (7 - i % 8)
    return base64.b64encode(result).decode()


def terrain(north=71.06, west=25.98):
    grid = {'north': north, 'west': west, 'dy': .01, 'dx': .02, 'height': 3, 'width': 3}
    return {'grid': grid, 'gridSignature': env._digest(grid),
            'cells': [[y, x, 100., 0., 0., 1.] for y in range(3) for x in range(3)],
            'seaMask': bits([1] * 9), 'validMask': bits([1] * 9)}


def query_result(source, query):
    name = query.split('[')[0]
    shape = [(int(b) - int(a)) // int(step) + 1
             for a, step, b in re.findall(r'\[(\d+):(\d+):(\d+)\]', query)]
    base = {'temperature': 6., 'salinity': 33., 'u_eastward': .3,
            'v_northward': .4, 'Uwind_eastward': 6., 'Vwind_northward': 8.}[name]
    frame = math.prod(shape[1:])
    values = [base + (i // frame) * (.1 if name == 'temperature' else 0) for i in range(math.prod(shape))]
    return {name + '.' + name: {'shape': shape, 'values': values}}


class NorwayEnvironmentTests(unittest.TestCase):
    def setUp(self):
        env._SNAPSHOTS.clear()

    def test_projection_matches_verified_norkyst_coordinates_in_south_and_north(self):
        examples = [(69.9,20.,1748903.7047615112,484874.3364149998),
                    (71.05,26.,1985556.1686773775,411580.65705058235),
                    (59.9,10.7,610980.381458038,206851.53375588823),
                    (60.3,5.3,509350.91602541506,492766.4520223385)]
        for lat, lon, wanted_x, wanted_y in examples:
            x, y = env.project(lat, lon, PROJECTION)
            self.assertAlmostEqual(x, wanted_x, places=5)
            self.assertAlmostEqual(y, wanted_y, places=5)

    def test_entire_mainland_view_keeps_source_reads_bounded(self):
        grid = {'north':71.5,'west':4.,'dy':14./180,'dx':28./170,'height':180,'width':170}
        region = env._window(grid, metadata())
        self.assertLessEqual(region['height'],128)
        self.assertLessEqual(region['width'],128)
        self.assertGreater(region['stride'],1)
        self.assertGreaterEqual(region['x0'],0)
        self.assertLess(region['x1'],metadata()['width'])
        self.assertLess(region['y1'],metadata()['height'])

    def test_one_fetch_serves_full_day_and_reopens_offline_with_signed_coordinates(self):
        pack = terrain()
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(env,'_fetch_metadata',return_value=metadata()) as meta, \
                    patch.object(env.environment,'ascii_query',side_effect=query_result) as request:
                first = env.fields_for_pack(pack,NOW,NOW,cache_dir=folder)
                later = env.fields_for_pack(pack,NOW+timedelta(hours=24),NOW,cache_dir=folder)
                self.assertEqual(meta.call_count,1)
                self.assertEqual(request.call_count,6)
            self.assertTrue(first['status']['timeAvailable'])
            self.assertTrue(later['status']['timeAvailable'])
            self.assertEqual(first['status']['state'],'available')
            self.assertEqual(first['status']['coveredSeaCells'],9)
            self.assertAlmostEqual(first['cells'][(0,0)]['currentSpeed'],.5,places=6)
            self.assertAlmostEqual(first['cells'][(0,0)]['windSpeed'],10.,places=6)
            self.assertGreater(later['cells'][(0,0)]['temperature'],first['cells'][(0,0)]['temperature'])
            self.assertEqual(first['gridSignature'],pack['gridSignature'])
            env._SNAPSHOTS.clear()
            with patch.object(env.environment,'ascii_query') as request, patch.object(env,'_fetch_metadata') as meta:
                saved = env.fields_for_pack(pack,NOW,NOW,False,cache_dir=folder)
                request.assert_not_called()
                meta.assert_not_called()
            self.assertEqual(saved['status']['state'],'available')
            self.assertEqual(saved['status']['regionSignature'],first['status']['regionSignature'])

    def test_other_region_cannot_inherit_cached_values_by_same_row_column(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(env,'_fetch_metadata',return_value=metadata()), \
                    patch.object(env.environment,'ascii_query',side_effect=query_result):
                original = env.fields_for_pack(terrain(),NOW,NOW,cache_dir=folder)
            other = env.fields_for_pack(terrain(60.32,5.3),NOW,NOW,False,cache_dir=folder)
            self.assertEqual(other['status']['state'],'unavailable')
            self.assertFalse(other['cells'])
            self.assertNotEqual(original['gridSignature'],other['gridSignature'])

    def test_bad_snapshot_signature_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(env,'_fetch_metadata',return_value=metadata()), \
                    patch.object(env.environment,'ascii_query',side_effect=query_result):
                env.fields_for_pack(terrain(),NOW,NOW,cache_dir=folder)
            path = next(Path(folder).glob('*.bin'))
            value = grid_store.read(path)
            value['sourceSignature'] = 'wrong-geography'
            grid_store.write(path,value)
            env._SNAPSHOTS.clear()
            result = env.fields_for_pack(terrain(),NOW,NOW,False,cache_dir=folder)
            self.assertEqual(result['status']['state'],'unavailable')
            self.assertFalse(result['cells'])

    def test_changed_metadata_geometry_cannot_reuse_an_old_signature(self):
        with tempfile.TemporaryDirectory() as folder:
            meta = metadata()
            meta['xOrigin'] = 100000.
            (Path(folder)/'metadata.json').write_text(json.dumps(meta))
            result = env.fields_for_pack(terrain(),NOW,NOW,False,cache_dir=folder)
            self.assertFalse(result['cells'])
            self.assertEqual(result['status']['state'],'unavailable')

    def test_retry_after_is_persisted_and_prevents_repeated_source_calls(self):
        error = urllib.error.HTTPError(env.SOURCE,429,'Rate limit',{'Retry-After':'1200'},None)
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(env,'_fetch_metadata',return_value=metadata()), \
                    patch.object(env.environment,'ascii_query',side_effect=error) as request:
                failed = env.fields_for_pack(terrain(),NOW,NOW,cache_dir=folder)
                repeated = env.fields_for_pack(terrain(),NOW,NOW,cache_dir=folder)
                self.assertEqual(request.call_count,1)
            self.assertGreaterEqual(failed['status']['nextAttempt'],NOW.timestamp()+1200)
            self.assertFalse(repeated['cells'])
            self.assertIn('delayed',repeated['status']['reason'])
            persisted = json.loads((Path(folder)/'provider.json').read_text())
            self.assertEqual(persisted['failures'],1)

    def test_forecast_cancellation_propagates_without_provider_failure_or_partial_cache(self):
        from forecast_jobs import Superseded
        def canceled(stage,done=0,total=0):
            if done == 2:
                raise Superseded()
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(env,'_fetch_metadata',return_value=metadata()), \
                patch.object(env.environment,'ascii_query',side_effect=query_result) as request:
            with self.assertRaises(Superseded):
                env.fields_for_pack(terrain(),NOW,NOW,cache_dir=folder,progress=canceled)
            self.assertEqual(request.call_count,2)
            self.assertFalse((Path(folder)/'provider.json').exists())
            self.assertFalse(list(Path(folder).glob('*.bin')))
            result = env.fields_for_pack(terrain(),NOW,NOW,cache_dir=folder)
            self.assertEqual(result['status']['state'],'available')

    def test_stale_cache_is_labelled_and_expired_cache_is_not_used(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(env,'_fetch_metadata',return_value=metadata()), \
                    patch.object(env.environment,'ascii_query',side_effect=query_result):
                env.fields_for_pack(terrain(),NOW,NOW,cache_dir=folder)
            later = NOW+timedelta(hours=4)
            result = env.fields_for_pack(terrain(),later,later,False,cache_dir=folder)
            self.assertEqual(result['status']['state'],'stale')
            self.assertTrue(result['cells'][(0,0)]['environmentStale'])
            later = NOW+timedelta(hours=25)
            result = env.fields_for_pack(terrain(),later,later,False,cache_dir=folder)
            self.assertFalse(result['status']['timeAvailable'])
            self.assertFalse(result['cells'])

    def test_missing_ocean_values_are_not_zero_and_wind_can_remain_available(self):
        def missing(source,query):
            item = query_result(source,query)
            if query.startswith('temperature'):
                next(iter(item.values()))['values'] = [-32767.] * len(next(iter(item.values()))['values'])
            return item
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(env,'_fetch_metadata',return_value=metadata()), \
                patch.object(env.environment,'ascii_query',side_effect=missing):
            result = env.fields_for_pack(terrain(),NOW,NOW,cache_dir=folder)
        self.assertIsNone(result['cells'][(0,0)]['temperature'])
        self.assertEqual(result['cells'][(0,0)]['windSpeed'],10.)
        self.assertEqual(result['status']['fieldCoverage']['temperature'],0)
        self.assertIn('temperature',result['status']['missingFields'])

    def test_unpublished_time_is_missing_without_nearest_frame_extrapolation(self):
        meta = metadata()
        meta['times'] = [value for value in meta['times'] if value <= NOW.timestamp()+6*3600]
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(env,'_fetch_metadata',return_value=meta), \
                patch.object(env.environment,'ascii_query',side_effect=query_result):
            result = env.fields_for_pack(terrain(),NOW+timedelta(hours=7),NOW,cache_dir=folder)
        self.assertFalse(result['status']['timeAvailable'])
        self.assertFalse(result['cells'])

    def test_wind_wave_estimate_requires_known_coast_and_marks_its_provenance(self):
        grid = {'north':70.,'west':20.,'dy':.01,'dx':.02,'height':5,'width':5}
        cell = [2,2,100.]
        sea = [1]*25
        valid = [1]*25
        wind = {'windSpeed':10.,'windDirection':0.}
        self.assertIsNone(env._wave(grid,cell,wind,base64.b64decode(bits(sea)),base64.b64decode(bits(valid))))
        sea[3*5+2] = 0
        wave = env._wave(grid,cell,wind,base64.b64decode(bits(sea)),base64.b64decode(bits(valid)))
        self.assertTrue(wave['waveEstimated'])
        self.assertGreater(wave['waveHeight'],0)
        self.assertIn('swell is not included',wave['waveSource'])
        valid[3*5+2] = 0
        self.assertIsNone(env._wave(grid,cell,wind,base64.b64decode(bits(sea)),base64.b64decode(bits(valid))))

    def test_offline_first_use_does_not_call_source_or_read_local_legacy_grids(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(env,'_fetch_metadata') as request, \
                patch.object(env.environment,'snapshot',side_effect=AssertionError('legacy grid accessed')):
            result = env.fields_for_pack(terrain(),NOW,NOW,False,cache_dir=folder)
            request.assert_not_called()
        self.assertFalse(result['cells'])
        self.assertFalse(result['status']['timeAvailable'])

    def test_intermediate_frames_skip_waves_and_return_independent_values(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(env,'_fetch_metadata',return_value=metadata()), \
                patch.object(env.environment,'ascii_query',side_effect=query_result), \
                patch.object(env,'_wave') as waves:
            first = env.fields_for_pack(terrain(),NOW,NOW,cache_dir=folder,include_waves=False)
            first['cells'][(0,0)]['temperature'] = 999.
            second = env.fields_for_pack(terrain(),NOW,NOW,cache_dir=folder,include_waves=False)
            waves.assert_not_called()
            self.assertFalse(second['status']['wavesRequested'])
            self.assertLess(second['cells'][(0,0)]['temperature'],20.)

    def test_connected_estimates_cannot_cross_land_corners_or_exceed_twelve_km(self):
        grid = {'north':70.,'west':20.,'dy':.01,'dx':.02,'height':3,'width':3}
        donor = {(0,0):{'temperature':6.,'salinity':33.,'currentEast':.3,'currentNorth':.4,
                        'currentSpeed':.5,'temperatureFront':2.,'environmentStale':False}}
        filled,count = env._fill_connected(grid,[[0,0,100.],[1,1,100.]],donor)
        self.assertEqual(count,0)
        self.assertNotIn((1,1),filled)
        filled,count = env._fill_connected(grid,[[0,0,100.],[1,0,100.],[1,1,100.]],donor)
        self.assertEqual(count,2)
        self.assertTrue(filled[(1,1)]['environmentEstimated'])
        self.assertGreater(filled[(1,1)]['estimateDistanceKm'],1.)
        self.assertIsNone(filled[(1,1)]['temperatureFront'])
        self.assertFalse('environmentEstimated' in donor[(0,0)])
        grid['dy'] = .1
        filled,count = env._fill_connected(grid,[[0,0,100.],[1,0,100.],[2,0,100.]],donor)
        self.assertIn((1,0),filled)
        self.assertNotIn((2,0),filled)

    def test_native_wet_differences_and_three_hour_changes_keep_real_units(self):
        region = {'width':3,'height':3,'stride':1,'sampleSpacingM':800.}
        fields = {}
        for name in env._VARIABLES:
            values = []
            for slot in range(3):
                for deep in range(1 if name.startswith(('Uwind','Vwind')) else 2):
                    for y in range(3):
                        for x in range(3):
                            value = {'temperature':6+x+2*y+.2*slot-deep,
                                     'salinity':33+.1*x-deep,
                                     'u_eastward':x+.1*slot,'v_northward':y+.2*slot,
                                     'Uwind_eastward':6.,'Vwind_northward':8.}[name]
                            values.append(value)
            fields[name] = values
        snapshot = {'region':region,'fields':fields}
        value = env._physical(snapshot,(1,1,0.),4,70.,metadata())
        self.assertAlmostEqual(value['temperatureFront'],2.5)
        self.assertAlmostEqual(value['convergence'],-2/800)
        self.assertAlmostEqual(value['vorticity'],0.)
        self.assertAlmostEqual(value['temperatureChange3h'],.2)
        self.assertAlmostEqual(value['currentChange3h'],math.hypot(.1,.2))
        self.assertAlmostEqual(value['thermalStratification'],1.)
        fields['temperature'][9*2+3] = None
        value = env._physical(snapshot,(1,1,0.),4,70.,metadata())
        self.assertIsNone(value['convergence'])
        region['stride'] = 2
        value = env._physical(snapshot,(1,1,0.),4,70.,metadata())
        self.assertIsNone(value['temperatureFront'])
        self.assertIsNone(value['convergence'])


if __name__ == '__main__':
    unittest.main()
