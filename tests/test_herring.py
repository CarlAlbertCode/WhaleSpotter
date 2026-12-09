import json
import math
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
import herring

NOW = datetime(2026, 11, 12, 12, tzinfo=timezone.utc)


class HerringTest(unittest.TestCase):
    def row(self, **kwargs):
        return dict(RegistrationDate='2026-11-12 10:00', WeightInTons=120,
                    BoatName='Test vessel', Type='DIREKTE', Species='NVG-sild',
                    Rute='#0408', AuctionNumber=12, **kwargs)

    def test_species_pens_ports_and_duplicates(self):
        row = self.row(); pen = dict(row, Type='LÅS'); other = dict(row, Species='Makrell')
        rows, excluded = herring.normalize([row,row,pen,other], '#0408', NOW)
        self.assertEqual(len(rows),1); self.assertEqual(rows[0]['tonnes'],120)
        self.assertEqual(excluded,1); self.assertNotIn('lat',rows[0])
        self.assertFalse(rows[0]['catchTimeKnown'])
        self.assertEqual(rows[0]['reportedAt'],'2026-11-12T09:00:00+00:00')

    def test_distinct_catch_lines_merge_without_volume_as_density(self):
        rows,_=herring.normalize([self.row(),dict(self.row(),WeightInTons=80)],'#0408',NOW)
        self.assertEqual(len(rows),1);self.assertEqual(rows[0]['tonnes'],200)

    def test_future_stale_and_invalid_catches_do_not_enter(self):
        rows,_=herring.normalize([dict(self.row(),RegistrationDate='2026-11-13 10:00'),
                                 dict(self.row(),WeightInTons=float('nan')),
                                 dict(self.row(),RegistrationDate='2026-10-01 10:00')],'#0408',NOW)
        self.assertEqual(rows,[])

    def test_timezone_summer_and_winter(self):
        self.assertEqual(herring.reported_time('2026-07-12 10:00').hour,8)
        self.assertEqual(herring.reported_time('2026-11-12 10:00').hour,9)

    def test_first_seen_blocks_retroactive_training(self):
        rows,_=herring.normalize([self.row()],'#0408',NOW)
        with patch.object(herring,'areas',return_value={'#0408':{'seaCells':1}}):
            self.assertFalse(herring.active_records(NOW-timedelta(hours=1),{'records':rows}))
            self.assertEqual(len(herring.active_records(NOW,{'records':rows})),1)

    def test_history_keeps_first_seen_and_survives_refresh(self):
        rows,_=herring.normalize([self.row()],'#0408',NOW)
        with tempfile.TemporaryDirectory() as folder,patch.object(herring,'DATA',Path(folder)):
            herring.archive(rows,NOW)
            next_rows,_=herring.normalize([self.row()],'#0408',NOW+timedelta(hours=3))
            result=herring.archive(next_rows,NOW+timedelta(hours=3))
            self.assertEqual(len(result),1);self.assertEqual(result[0]['firstSeenAt'],NOW.isoformat())

    def test_no_edges_cross_disconnected_water_in_one_block(self):
        cells=[[0,0,100],[0,2,100],[2,2,100]]
        nodes,index=herring.make_graph(cells,lambda c:(70-c[0]*.004,20+c[1]*.012))
        self.assertEqual(len(nodes),3)
        self.assertTrue(all(not n['edges'] for n in nodes))

    def test_flux_stays_nonnegative_conserves_and_respects_direction(self):
        rates=[[(1,.002)],[(0,.0001)]]
        result=herring.transport([1.,0.],rates,10800)
        self.assertAlmostEqual(sum(result),1.,places=10)
        self.assertTrue(all(v>=0 for v in result));self.assertGreater(result[1],result[0])
        reverse=herring.transport([0.,1.],[[(1,.0001)],[(0,.002)]],10800)
        self.assertAlmostEqual(result[1],reverse[0],places=10)
        self.assertEqual(herring.transport([0.,0.],rates,10800),[0.,0.])

    def test_range_boundary_loses_support_instead_of_piling_up(self):
        result=herring.transport([1.],[ [(-1,.001)] ],3600)
        self.assertGreaterEqual(result[0],0);self.assertLess(result[0],.05)

    def test_deep_and_surface_current_scenarios_differ(self):
        n={'lat':70,'lon':21};v={'currentEast':.4,'currentNorth':0,'currentEast50m':-.4,'currentNorth50m':0}
        a=herring.velocity(n,v,NOW,0);b=herring.velocity(n,v,NOW,2)
        self.assertGreater(a[0],0);self.assertLess(b[0],0)
        self.assertEqual(herring.velocity(n,{},NOW,0),(0,0))

    def test_winter_has_no_fixed_southward_migration(self):
        cells=[[0,0,100],[4,0,100],[3,0,100],[2,0,100],[1,0,100],[5,0,100],[6,0,100],[7,0,100]]
        nodes,index=herring.make_graph(cells,lambda c:(70-c[0]*.004,20))
        env={tuple(c[:2]):{'currentEast':0.,'currentNorth':0.,'temperature':6.} for c in cells}
        winter=herring.transition_rates(nodes,env,NOW,1)
        spring=herring.transition_rates(nodes,env,NOW.replace(month=1),1)
        self.assertGreater(sum(r for j,r in spring[0]),sum(r for j,r in winter[0]))

    def test_double_encoded_provider_json(self):
        value={'#0408':{'Volume':10}}
        self.assertEqual(herring.decode(json.dumps(json.dumps(value))),value)
        self.assertEqual(herring.decode(json.dumps(value)),value)

    def test_provider_failure_does_not_replace_good_snapshot(self):
        with tempfile.TemporaryDirectory() as folder,patch.object(herring,'DATA',Path(folder)):
            herring.write('herring_latest.json',{'records':[{'id':'saved'}]})
            with patch.object(herring,'request',side_effect=OSError('offline')):
                with self.assertRaises(OSError):herring.fetch(NOW)
            self.assertEqual(herring.read('herring_latest.json')['records'][0]['id'],'saved')

    def test_budget_excludes_future_unknown_and_no_catch_is_not_absence(self):
        with patch.object(herring,'areas',return_value={'#0408':{'seaCells':3},'#0415':{'seaCells':0}}),patch.object(herring,'read',return_value={'records':[]}):
            summary=herring.summary(NOW)
        self.assertEqual(summary['localReports'],0)
        self.assertFalse(summary['validatedMovement'])


    def test_catch_strength_deduplicates_vessel_days_not_tonnage(self):
        import habitat
        node={'area':1.,'keys':[(0,0)],'lat':70.,'lon':21.,'depth':100,'edges':[]}
        row={'area':'#0408','vessel':'one','reportedAt':NOW.isoformat(),'tonnes':5}
        with patch.object(herring,'graph',return_value=([node],{(0,0):0})),patch.object(herring,'areas',return_value={'#0408':{'seaCells':1,'spans':[[0,0,0]]}}),patch.object(habitat,'science_score',return_value=(20,None)),patch.object(habitat,'cells_by_key',return_value={(0,0):[0,0,100]}),patch.object(habitat,'coordinate',return_value=(70,21)):
            with patch.object(herring,'active_records',return_value=[(row,0)]):one=herring.initial(NOW,'both')[1][0]
            with patch.object(herring,'active_records',return_value=[(row,0)]*50):repeated=herring.initial(NOW,'both')[1][0]
            with patch.object(herring,'active_records',return_value=[(row,0),(dict(row,vessel='two',tonnes=10000),0)]):two=herring.initial(NOW,'both')[1][0]
        self.assertAlmostEqual(one,repeated);self.assertGreater(two,one);self.assertLessEqual(two,.65)

    def test_first_refresh_fetches_reporting_areas_before_catches(self):
        grid = {'areas': {'#0408': {'seaCells': 1}}}
        with tempfile.TemporaryDirectory() as folder, patch.object(herring, 'DATA', Path(folder)):
            herring.areas.cache_clear()
            try:
                with patch.object(herring, 'request', side_effect=[{'shape': {}}, {}]) as fetch, \
                        patch('build_herring_areas.build', return_value=grid):
                    self.assertEqual(herring.fetch(NOW)['status'], 'available')
                self.assertEqual([call.args[0] for call in fetch.call_args_list],
                                 ['CatchAreas', 'CatchFigures/7D/nb-NO'])
                self.assertEqual(herring.areas(), grid['areas'])
            finally:
                herring.areas.cache_clear()

    def test_future_field_is_finite_bounded_and_uses_forecast_currents(self):
        node0={'area':202500.,'keys':[(0,0)],'lat':70.,'lon':21.,'depth':100,'edges':[(1,1.,0.,450.)]}
        node1={'area':202500.,'keys':[(0,1)],'lat':70.,'lon':21.012,'depth':100,'edges':[(0,-1.,0.,450.)]}
        fields={k:{'currentEast':.4,'currentNorth':0.} for k in [(0,0),(0,1)]}
        import environment
        herring._CACHE.clear()
        with patch('herring_environment.fields',return_value={}),patch.object(herring,'graph',return_value=([node0,node1],{(0,0):0,(0,1):1})),patch.object(herring,'initial',return_value=([.4*202500,.1*202500],[.3*202500,0.],{0:1},[0.,0.])),patch.object(environment,'water_fields',return_value=fields) as forecast:
            now=herring.forecast(NOW,0);future=herring.forecast(NOW,3)
            self.assertGreater(forecast.call_args.args[0],NOW)
            self.assertGreater(future[(0,1)][1],now[(0,1)][1])
            self.assertTrue(all(0<=r[0]<=.4 and 0<=r[1]<=.3 and math.isfinite(r[2]) for r in future.values()))
        herring._CACHE.clear()


    def test_uniform_density_does_not_create_false_coastal_hotspots(self):
        nodes=[{'keys':[(0,0)],'lat':70,'lon':21,'depth':100,'area':200000.,'edgeWidths':{1:450.},'edges':[(1,1.,0.,900.)]},
               {'keys':[(0,1),(0,2)],'lat':70,'lon':21.02,'depth':100,'area':400000.,'edgeWidths':{0:450.},'edges':[(0,-1.,0.,900.)]}]
        rates=herring.transition_rates(nodes,{},NOW,1)
        mass=herring.transport([.4*200000,.4*400000],rates,24*3600)
        self.assertAlmostEqual(mass[0]/200000,.4,places=10)
        self.assertAlmostEqual(mass[1]/400000,.4,places=10)


    def test_provider_correction_removes_live_support_but_keeps_archive(self):
        rows,_=herring.normalize([self.row()],'#0408',NOW)
        with tempfile.TemporaryDirectory() as folder,patch.object(herring,'DATA',Path(folder)):
            herring.archive(rows,NOW)
            self.assertEqual(herring.archive([],NOW+timedelta(hours=3),['#0408']),[])
            import sqlite3
            with sqlite3.connect(Path(folder)/'herring_history.sqlite3') as con:
                stored=json.loads(con.execute('SELECT payload FROM catches').fetchone()[0])
            self.assertIn('supersededAt',stored)
            self.assertEqual(stored['firstSeenAt'],NOW.isoformat())

    def test_wider_domain_keeps_exact_original_tour_mask(self):
        import habitat
        cells=herring.movement_grid()['cells']
        self.assertEqual({tuple(c[:2]) for c in cells if c[4]},set(habitat.cells_by_key()))
        self.assertTrue(any(not c[4] for c in cells))
        self.assertTrue(all(c[3]<=75 for c in cells))
        self.assertEqual(habitat.grid()['maxHours'],3.5)

    def test_range_boundary_splits_nodes_without_wall_or_immediate_leak(self):
        cells=[[0,x,100,0 if x<2 else .4,1 if x<2 else 0,0] for x in range(4)]
        nodes,index=herring.make_graph(cells,lambda c:(70,21+c[1]*.012),split_range=True)
        self.assertNotEqual(index[(0,1)],index[(0,2)])
        self.assertEqual(len(nodes),2)
        self.assertFalse(any(n['rangeEdge'] for n in nodes))
        initial=[0.,nodes[1]['area']*.5]
        fields={tuple(c[:2]):{'currentEast':-.5,'currentNorth':0.} for c in cells}
        inward=herring.transport(initial,herring.transition_rates(nodes,fields,NOW,1),10800)
        outward=herring.transport(initial,herring.transition_rates(nodes,{k:dict(v,currentEast=.5) for k,v in fields.items()},NOW,1),10800)
        self.assertEqual(initial[0],0.)
        self.assertGreater(inward[0],outward[0]);self.assertGreater(inward[0],0)
        self.assertAlmostEqual(sum(inward),sum(initial),places=6)

    def test_outside_catch_is_traced_without_becoming_instant_local_evidence(self):
        import habitat
        cells=[[0,x,100,0,1 if x<2 else 0,0] for x in range(4)]
        nodes,index=herring.make_graph(cells,lambda c:(70,21+c[1]*.012),True)
        row={'area':'#outside','vessel':'test','reportedAt':NOW.isoformat()}
        areas={'#outside':{'seaCells':0,'spans':[],'movementSeaCells':2,'movementSpans':[[0,2,3]]}}
        with patch.object(herring,'graph',return_value=(nodes,index)),patch.object(herring,'areas',return_value=areas),patch.object(herring,'active_records',return_value=[(row,0)]),patch.object(habitat,'science_score',return_value=(20,None)),patch('fishing_activity.support',return_value={}):
            seasonal,catch,ages,incoming=herring.initial(NOW,'both')
        self.assertEqual(catch[0],0);self.assertGreater(catch[1],0);self.assertEqual(catch,incoming)

    def test_future_output_stays_local_and_incoming_is_subset(self):
        cells=[[0,x,100,0,1 if x<2 else 0,0] for x in range(4)]
        nodes,index=herring.make_graph(cells,lambda c:(70,21+c[1]*.012),True)
        mass=[0.,nodes[1]['area']*.4]
        fields={tuple(c[:2]):{'currentEast':-.4,'currentNorth':0.} for c in cells}
        herring._CACHE.clear()
        with patch.object(herring,'graph',return_value=(nodes,index)),patch.object(herring,'initial',return_value=([0.,0.],mass,{},mass)),patch('herring_environment.fields',return_value=fields),patch('environment.water_fields',return_value={}):
            current=herring.forecast(NOW,0);future=herring.forecast(NOW,3)
        self.assertEqual(set(current),{(0,0),(0,1)})
        self.assertEqual(current[(0,0)][1],0)
        self.assertGreater(future[(0,0)][4],0)
        self.assertLessEqual(future[(0,0)][4],future[(0,0)][1])
        herring._CACHE.clear()

    def test_coastal_centroids_do_not_rotate_the_shared_face_normal(self):
        cells=[[y,x,100] for y,x in [(0,3),(1,3),(2,3),(2,4),(2,5),(3,4),(3,5)]]
        nodes,index=herring.make_graph(cells,lambda c:(70-c[0]*.004,21+c[1]*.012))
        i=index[(2,3)];j=index[(2,4)]
        edge=next(e for e in nodes[i]['edges'] if e[0]==j)
        self.assertEqual(edge[1],1.);self.assertEqual(edge[2],0.)
