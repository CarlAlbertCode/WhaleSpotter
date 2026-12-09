import json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch,MagicMock
from datetime import datetime,timezone,timedelta
import environment as env
import environment_learning as learning
import habitat


class EnvironmentGridTest(unittest.TestCase):
    def test_dap_arrays_keep_dimensions_and_reject_truncation(self):
        text='Dataset {}\n---------------------------------------------\ntemperature.temperature[1][2][2]\n[0][0], 1, 2\n[0][1], -32767, 4\n'
        item=env.parse_ascii(text)['temperature.temperature']
        self.assertEqual(env.unpack(item['values'],(.001,10,-32767)),[10.001,10.002,None,10.004])
        with self.assertRaises(ValueError):env.parse_ascii(text.replace(', 4',''))
        self.assertIsNone(env.unpack([float('nan')],(1,0,0))[0])

    def test_missing_and_stale_are_never_zero_conditions(self):
        now=datetime(2026,11,5,16,tzinfo=timezone.utc)
        sample={'retrievedAt':(now-timedelta(days=3)).isoformat(),'times':[now.isoformat()]}
        with patch.object(env,'snapshot',return_value=sample):self.assertIsNone(env.frame(now,now))
        sample['retrievedAt']=now.isoformat()
        with patch.object(env,'snapshot',return_value=sample):
            self.assertIsNone(env.frame(now+timedelta(hours=2),now))
            self.assertIsNotNone(env.frame(now,now))
        self.assertIsNone(env.similarity({},{}))

    def test_bundled_mapping_resolves_downloaded_fields(self):
        import grid_store

        now = datetime(2026, 11, 5, 16, tzinfo=timezone.utc)
        grid = env.grid(1600)
        size = grid['width'] * grid['height']
        candidates = [row for row in grid['mapping']
                      if 0 <= row[2] < grid['height'] and 0 <= row[3] < grid['width']]
        self.assertGreater(len(candidates), 1000)
        first, second = candidates[0], next(row for row in candidates if row[2:] != candidates[0][2:])
        fields = {
            'temperature': [6.] * size + [4.] * size,
            'salinity': [34.] * (2 * size),
            'u_eastward': [.3] * (2 * size),
            'v_northward': [.4] * (2 * size),
            'Uwind_eastward': [0.] * size,
            'Vwind_northward': [5.] * size,
        }
        fields['temperature'][size + second[2] * grid['width'] + second[3]] = None
        snapshot = {'retrievedAt':now.isoformat(), 'times':[now.isoformat()],
                    'sampleSpacingM':1600, 'fields':fields}
        with tempfile.TemporaryDirectory() as directory, patch.object(env, 'DATA', Path(directory)), \
                patch.object(env, '_grids', return_value=grid):
            grid_store.write(Path(directory) / 'environment_latest.bin', snapshot)
            values = env.fields_at(now, now)
            near = env.cell_values(*first[:2], values)
            other = env.cell_values(*second[:2], values)
            self.assertEqual(near['temperature'], 6.)
            self.assertEqual(near['temperature50m'], 4.)
            self.assertAlmostEqual(near['currentSpeed'], .5)
            self.assertIsNone(other['temperature50m'])

    def test_refresh_obeys_persisted_backoff_without_requests(self):
        now=datetime(2026,11,5,tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as directory,patch.object(env,'DATA',Path(directory)):
            env.write_json(Path(directory)/'environment_status.json',{k:{'nextAttempt':now.timestamp()+3600} for k in ('physical','oxygen','chlorophyll','waves','herring','herringPhysical','gfw')})
            with patch.object(env,'fetch_physical') as physical,patch.object(env,'fetch_chlorophyll') as chl,patch.object(env,'fetch_oxygen') as oxygen,patch('herring.fetch') as prey,patch('herring_environment.fetch') as outer,patch('fishing_activity.fetch') as fishing:
                env.refresh(now)
                physical.assert_not_called();chl.assert_not_called();oxygen.assert_not_called();prey.assert_not_called();outer.assert_not_called();fishing.assert_not_called()

    def test_snapshot_frozen_without_looking_at_future_outcomes(self):
        at=datetime(2026,11,5,16,tzinfo=timezone.utc)
        c=habitat.eligible_cells()[100];lat,lon=habitat.coordinate(c)
        with tempfile.TemporaryDirectory() as directory,patch.object(learning,'DATA',Path(directory)),patch.object(learning,'representatives',return_value=[(learning.key(lat,lon),c,lat,lon)]),patch.object(env,'water_fields',return_value={(c[0],c[1]):{'temperature':6.,'currentEast':.3}}),patch.object(env,'snapshot',return_value={'retrievedAt':at.isoformat()}):
            self.assertEqual(learning.capture(at),1)
            self.assertEqual(learning.capture(at+timedelta(hours=1)),0)
            with learning.connect() as con:
                frozen=json.loads(con.execute('SELECT features FROM samples').fetchone()[0])
                self.assertEqual(frozen['temperature'],6.)
                self.assertEqual(frozen['salinityMissing'],1)
                self.assertIsNone(con.execute('SELECT target FROM samples').fetchone()[0])
            self.assertFalse(learning.train()['validated'])

    def test_no_visit_is_censored_and_repeated_one_point_is_not_effort(self):
        self.assertEqual(learning.classify_visit([],False),-1)
        repeated=[(123,'2026-11-05T12:00:00Z')]*10
        self.assertEqual(learning.classify_visit(repeated,True),-1)
        visit=[(123,f'2026-11-05T12:{minute:02d}:00Z') for minute in (0,4,8,12)]
        self.assertEqual(learning.classify_visit(visit,False),0)
        self.assertEqual(learning.classify_visit(visit,True),1)

    def test_delayed_ais_gets_four_days_before_labels_close(self):
        issued=datetime(2026,11,1,12,tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as directory,patch.object(learning,'DATA',Path(directory)):
            with learning.connect() as con:
                con.execute('INSERT INTO samples VALUES(?,?,?,?,?,?,?)',(issued.isoformat(),'[1550, 150]',69.75,19.5,'{}','{}',None))
            with patch('run.connect') as ais:
                learning.label_finished(issued+timedelta(days=3))
                ais.assert_not_called()
                ais.return_value.__enter__.return_value.execute.return_value.fetchall.return_value=[]
                learning.label_finished(issued+timedelta(days=5))
            with learning.connect() as con:self.assertEqual(con.execute('SELECT target FROM samples').fetchone()[0],-1)
