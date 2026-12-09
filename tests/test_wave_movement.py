import math,tempfile,unittest,json
from pathlib import Path
from datetime import datetime,timezone,timedelta
from unittest.mock import patch
import wave_physics as waves, movement_evidence as movement, habitat,run,environment_learning as learning

class WaveMovementTest(unittest.TestCase):
    def test_dispersion_deep_shallow_and_energy(self):
        deep=waves.physics(2,10,2000);shallow=waves.physics(2,10,1)
        self.assertAlmostEqual(deep['waveSpeed'],9.81*10/(2*math.pi),places=5)
        self.assertAlmostEqual(deep['waveGroupSpeed'],deep['waveSpeed']/2,places=5)
        self.assertLess(abs(shallow['waveSpeed']-math.sqrt(9.81)),.05)
        self.assertAlmostEqual(waves.physics(4,10,2000)['waveEnergyFlux'],4*deep['waveEnergyFlux'],places=4)
        self.assertEqual(waves.physics(None,10,100),{})

    def test_estimated_waves_are_flagged_and_respond_to_wind(self):
        with patch.object(waves,'wind_fetch',return_value=5000):
            low=waves.estimated(0,0,{'windSpeed':5,'windDirection':90},100)
            high=waves.estimated(0,0,{'windSpeed':15,'windDirection':90},100)
        self.assertTrue(high['waveEstimated']);self.assertGreater(high['waveHeight'],low['waveHeight'])
        self.assertIsNone(waves.estimated(0,0,{},100))

    def test_independent_consensus_not_repeated_messages(self):
        now=datetime(2026,11,6,12,tzinfo=timezone.utc)
        e={'mmsi':1,'day':'2026-11-06','time':'11:30','lat':70.1,'lon':21.3,'encounterProxy':True}
        with patch.object(run,'near_harbor',return_value=False),patch.object(run,'in_tromso_exclusion',return_value=False),patch.object(habitat,'nearest_cell',return_value=[1,1]),patch.object(habitat,'water_distances',return_value={(1,1):0}):
            one=movement.boat_support([e],now,0)[(1,1)]
            duplicate=movement.boat_support([e]*20,now,0)[(1,1)]
            two=movement.boat_support([e,dict(e,mmsi=2)],now,0)[(1,1)]
        self.assertEqual(one,duplicate);self.assertGreater(two[0],one[0]);self.assertEqual(two[1],2)
        with patch.object(run,'near_harbor',return_value=True):self.assertEqual(movement.boat_support([e],now,0),{})

    def test_report_future_support_decays_and_stays_on_water(self):
        now=datetime(2026,11,6,12,tzinfo=timezone.utc);r={'lat':70.1,'lon':21.3,'time':now.isoformat(),'species':'Orca'}
        with patch.object(run,'near_harbor',return_value=False),patch.object(run,'in_tromso_exclusion',return_value=False),patch.object(habitat,'nearest_cell',return_value=[1,1]),patch.object(habitat,'water_distances',return_value={(1,1):0}):
            current=movement.report_support([r],now,0,'both');future=movement.report_support([r],now,12,'both')
            self.assertGreater(current[(1,1)][0],future[(1,1)][0]);self.assertEqual(set(future),{(1,1)})
            self.assertEqual(movement.report_support([r],now,0,'humpback'),{})

    def test_reports_label_only_preexisting_forecasts_and_keep_provenance(self):
        now=datetime(2026,11,6,12,tzinfo=timezone.utc);cell=json.dumps(learning.key(70.1,21.3))
        with tempfile.TemporaryDirectory() as directory,patch.object(learning,'DATA',Path(directory)),patch.object(run,'read_sightings',return_value=[{'lat':70.1,'lon':21.3,'time':now.isoformat()}]),patch.object(run,'near_harbor',return_value=False),patch.object(run,'in_tromso_exclusion',return_value=False):
            with learning.connect() as con:
                for at in (now-timedelta(hours=1),now+timedelta(hours=1)):
                    con.execute('INSERT INTO samples VALUES(?,?,?,?,?,?,?)',(at.isoformat(),cell,70.1,21.3,'{}','{}',None))
            learning.apply_reports()
            with learning.connect() as con:
                self.assertEqual(con.execute('SELECT target FROM samples ORDER BY issued').fetchall(),[(1,),(None,)])
                self.assertEqual(con.execute('SELECT COUNT(*) FROM report_labels').fetchone()[0],1)

    def test_pixel_ledgers_explain_fixed_scale_and_do_not_paint_land(self):
        at=datetime(2026,11,6,6,tzinfo=timezone.utc)
        with patch.object(run,'read_sightings',return_value=[]):f=habitat.build_forecast([],[],at,6)
        eligible={tuple(c[:2]) for c in habitat.eligible_cells()}
        for c in f['cells']:
            self.assertIn(tuple(c[:2]),eligible)
            self.assertLessEqual(abs(sum(c[3:10])-c[2]),.051)
            self.assertGreaterEqual(c[2],0);self.assertLessEqual(c[2],100)
            self.assertLessEqual(c[7],10);self.assertLessEqual(c[8],45)

    def test_fjord_donors_follow_water_not_across_land(self):
        import environment
        sea={(0,0):[],(1,0):[],(2,0):[],(2,1):[],(2,2):[],(1,2):[],(0,2):[]}
        missing=tuple(k for k in sea if k!=(0,2))
        with patch.object(habitat,'cells_by_key',return_value=sea),patch.object(habitat,'grid',return_value={'dy':.004,'dx':.012,'north':70}),patch.object(environment,'mapping',return_value={k:k for k in sea}):
            environment._water_donors.cache_clear();donors=environment._water_donors(missing)[(0,0)]
            self.assertEqual(donors[0][0],(0,2));self.assertGreater(donors[0][1],2.5)
        environment._water_donors.cache_clear()

    def test_fjord_estimate_preserves_vectors_and_flags(self):
        import environment
        v={'temperature':6.,'currentEast':.2,'currentNorth':0.,'windSpeed':8.,'windDirection':359.}
        out=environment.interpolate({(0,0):v,(0,1):dict(v,temperature=8.,windDirection=1.)},[((0,0),1),((0,1),1)])
        self.assertEqual(out['temperature'],7.);self.assertTrue(out['environmentEstimated'])
        self.assertTrue(out['windDirection']<1 or out['windDirection']>359)
        self.assertAlmostEqual(out['currentSpeed'],.2)

    def test_future_boat_evidence_expands_through_water_and_responds_to_conditions(self):
        now=datetime(2026,11,6,12,tzinfo=timezone.utc)
        e={'mmsi':1,'day':'2026-11-06','time':'11:30','lat':70.1,'lon':21.3,'encounterProxy':True}
        def water(start,radius):return {(1,1):0,**({(2,2):10} if radius>=10 else {})}
        with patch.object(run,'near_harbor',return_value=False),patch.object(run,'in_tromso_exclusion',return_value=False),patch.object(habitat,'nearest_cell',return_value=[1,1]),patch.object(habitat,'water_distances',side_effect=water):
            self.assertNotIn((2,2),movement.boat_support([e],now,0))
            future=movement.boat_support([e],now,3)
            self.assertIn((2,2),future);self.assertEqual(future[(2,2)][2],(70.1,21.3))
        calm=movement.transition(70.1,21.4,(70.1,21.3),{'currentEast':.5,'currentNorth':0},{'waveHeight':.2},3,80)
        rough=movement.transition(70.1,21.4,(70.1,21.3),{'currentEast':-.5,'currentNorth':0},{'waveHeight':4},3,80)
        self.assertGreater(calm,rough)
