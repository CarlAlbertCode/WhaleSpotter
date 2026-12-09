import json,math,random,unittest
from datetime import datetime,timezone,timedelta
from unittest.mock import patch
import environment as env
import environment_learning as learning
import predictive_model as model
import wave_physics as waves

class ForecastPrecisionTest(unittest.TestCase):
    def test_interpolation_never_bridges_gaps_or_missing_values(self):
        at=datetime(2026,11,12,12,tzinfo=timezone.utc)
        snap={'retrievedAt':at.isoformat(),'times':[at.isoformat(),(at+timedelta(hours=3)).isoformat()]}
        a,b,w=env.time_bracket(snap,at+timedelta(hours=1),at)
        self.assertEqual((a,b),(0,1));self.assertAlmostEqual(env.blend(2.,8.,w),4.,places=3)
        self.assertIsNone(env.blend(None,8.,w));self.assertIsNone(env.blend(2.,None,w))
        snap['times'][1]=(at+timedelta(hours=9)).isoformat()
        self.assertIsNone(env.time_bracket(snap,at+timedelta(hours=2),at))

    def test_current_derivatives_use_native_grid_spacing_and_depth_shear(self):
        g={'width':3,'height':3,'sampleSpacingM':800,'coordinates':[[70,70]]*9}
        data={'sampleSpacingM':800,'fields':{},'times':['2026-11-12T12:00:00+00:00']}
        for name,value in [('temperature',6),('salinity',34),('u_eastward',0),('v_northward',0)]:data['fields'][name]=[float(value)]*18
        data['fields']['Uwind_eastward']=[0.]*9;data['fields']['Vwind_northward']=[0.]*9
        for i in range(9):
            y,x=divmod(i,3);data['fields']['u_eastward'][i]=x*.08;data['fields']['v_northward'][i]=y*.08
        env._frame_values.cache_clear()
        with patch.object(env,'grid',return_value=g),patch.object(env,'_snapshot',return_value=data):
            values=env._frame_values(123,0)[4]
            self.assertAlmostEqual(values['convergence'],-.0002)
            self.assertAlmostEqual(values['vorticity'],0.)
            self.assertAlmostEqual(values['currentShear'],math.hypot(.08,.08)/50)
            self.assertIsNone(values['temperatureChange3h'])
        env._frame_values.cache_clear()

    def test_wave_interpolation_wraps_north_and_recomputes_physics(self):
        data={'fields':{'hs':[1.,3.],'tp':[4.,8.],'thq':[350.,10.]}}
        waves._values.cache_clear()
        with patch.object(waves,'grid',return_value={'width':1,'height':1,'depth':[100]}),patch.object(waves,'_snapshot',return_value=data):
            value=waves._values(123,0,1,.5)[0]
            self.assertEqual(value['waveDirection'],0.)
            self.assertEqual(value['waveHeight'],2.);self.assertEqual(value['wavePeriod'],6.)
            self.assertAlmostEqual(value['waveSpeed'],waves.physics(2.,6.,100)['waveSpeed'])
        waves._values.cache_clear()

    def test_native_and_legacy_device_caches_use_their_own_mapping(self):
        legacy=env.grid(1600);native=env.grid(800)
        self.assertEqual(legacy['stride'],2);self.assertEqual(native['stride'],1)
        self.assertGreater(native['width']*native['height'],3.5*legacy['width']*legacy['height'])
        self.assertEqual(len(native['mapping']),len(legacy['mapping']))
        with patch.object(env,'snapshot',return_value={'sampleSpacingM':1600}):self.assertEqual(env.grid()['stride'],2)
        with patch.object(env,'snapshot',return_value={'sampleSpacingM':800}):self.assertEqual(env.grid()['stride'],1)

    def test_nonlinear_candidate_generalizes_and_serializes(self):
        rng=random.Random(73)
        def rows(n):
            out=[]
            for _ in range(n):
                temp=rng.uniform(0,12);current=rng.random();label=int(3<temp<8 and current<.7)
                out.append(({'temperature':temp,'current':current},label))
            return out
        train,test=rows(800),rows(350);names=('temperature','current')
        nonlinear=model.fit_boosted(train,names);linear=model._fit(train,names)
        labels=[y for _,y in test]
        score=lambda m:model._brier([model.predict(m,f) for f,_ in test],labels)
        self.assertLess(score(nonlinear),score(linear)-.04)
        restored=json.loads(json.dumps(nonlinear));self.assertEqual(model.predict(restored,test[0][0]),model.predict(nonlinear,test[0][0]))

    def test_solar_height_handles_polar_night_and_midnight_sun(self):
        self.assertLess(learning.solar_elevation(70,21,datetime(2026,12,21,10,tzinfo=timezone.utc)),0)
        self.assertGreater(learning.solar_elevation(70,21,datetime(2026,6,21,22,tzinfo=timezone.utc)),0)

    def test_environment_validation_keeps_overlapping_outcomes_out_of_training(self):
        start=datetime(2026,10,1,tzinfo=timezone.utc);rows=[];fits=[]
        for day in range(24):
            for slot in range(8):
                for region in range(4):
                    at=start+timedelta(days=day,hours=slot*3);f=dict.fromkeys(learning.NAMES,0.)
                    f['issuedTestOnly']=at.timestamp();rows.append((at.isoformat(),json.dumps([region*4,0]),json.dumps(f),(slot+region)%2))
        def fit(values,names,kind='linear'):
            fits.append(values);return {}
        with patch.object(model,'fit_candidate',side_effect=fit),patch.object(model,'predict',return_value=.5):report=learning.evaluate(rows)
        boundary=datetime.fromisoformat(report['testFrom']).replace(tzinfo=timezone.utc).timestamp()
        self.assertEqual(report['purgeHours'],6);self.assertFalse(report['validated'])
        self.assertTrue(fits)
        for values in fits:self.assertTrue(all(f['issuedTestOnly']+21600<=boundary for f,_ in values))

    def test_old_environment_examples_reuse_frozen_inputs_without_relabeling(self):
        import tempfile
        from pathlib import Path
        import habitat
        now=datetime(2026,11,12,12,tzinfo=timezone.utc);at=now-timedelta(days=3)
        c=habitat.eligible_cells()[100];lat,lon=habitat.coordinate(c)
        values=dict.fromkeys(learning.NAMES,0.);values.update(temperature=6.,salinity=34.,currentEast=.2,currentNorth=.1)
        with tempfile.TemporaryDirectory() as folder,patch.object(learning,'DATA',Path(folder)):
            with learning.connect() as con:
                con.execute('INSERT INTO samples VALUES(?,?,?,?,?,?,?)',((at-timedelta(hours=3)).isoformat(),json.dumps(learning.key(lat,lon)),lat,lon,json.dumps(values),json.dumps({'forecastAt':at.isoformat()}),None))
            result=learning.past_conditions(lat,lon,at,now)
            self.assertEqual(result['temperature'],6.);self.assertTrue(result['archivedConditions'])
            with learning.connect() as con:self.assertIsNone(con.execute('SELECT target FROM samples').fetchone()[0])
            self.assertIsNone(learning.past_conditions(lat,lon,at+timedelta(hours=8),now))

    def test_old_frame_mapping_stays_correct_during_native_refresh(self):
        frame=env.PhysicalFrame(1600);frame.extend([None,{'temperature':6.},None,None])
        with patch.object(env,'grid',return_value={'width':2,'height':2,'sampleSpacingM':1600}) as grid,patch.object(env,'_mapping',return_value={(0,0):(0,1)}) as mapping:
            self.assertEqual(env.cell_values(0,0,frame)['temperature'],6.)
            grid.assert_called_once_with(1600);mapping.assert_called_once_with(1600)
