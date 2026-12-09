import unittest
from unittest.mock import patch
from datetime import datetime,timezone
import habitat
import run


class HabitatTest(unittest.TestCase):
    def test_hindcast_excludes_later_survey(self):
        cutoff=datetime(2025,11,5,tzinfo=timezone.utc)
        self.assertEqual([s['id'] for s in habitat.available_sources(cutoff)],['hi-winter-2024'])
        result=habitat.hindcast()
        self.assertFalse(result['independentWhaleValidation'])
        self.assertEqual(len(result['sites']),3)

    def test_all_water_cells_respect_one_way_range(self):
        g=habitat.grid()
        self.assertGreater(len(g['cells']),50000)
        self.assertLessEqual(max(c[3] for c in g['cells']),25*1.852*3.5)
        self.assertTrue(all(c[2]>2 for c in g['cells']))
        self.assertIsNone(habitat.nearest_cell(60,10))

    def test_land_and_harbors_are_not_forecast_cells(self):
        cells={(c[0],c[1]) for c in habitat.eligible_cells()}
        self.assertTrue(all(not run.near_harbor(*habitat.coordinate(c)) for c in habitat.eligible_cells()))
        g=habitat.grid();lat,lon=69.665,18.970
        self.assertNotIn((int((g['north']-lat)/g['dy']),int((lon-g['west'])/g['dx'])),cells)

    def test_research_drives_forecast_without_boats(self):
        now=datetime(2026,11,5,tzinfo=timezone.utc)
        forecast=habitat.build_forecast([],[],now)
        self.assertTrue(forecast['areas'])
        self.assertFalse(forecast['probability'])
        self.assertEqual(forecast['weights']['seasonalSurvey'],.10)
        self.assertTrue(all(a['confidenceLabel']=='limited' for a in forecast['areas']))
        self.assertTrue(all(a['patternScore']==0 and a['activityScore']==0 for a in forecast['areas']))
        self.assertTrue(all(a['travelHours']<=3.5 for a in forecast['areas']))

    def test_skip_changes_route_and_keeps_new_suggestions_outside_searched_water(self):
        now=datetime(2026,11,5,16,tzinfo=timezone.utc)
        first=habitat.build_forecast([],[],now)
        a=first['areas'][0];origin=(a['lat'],a['lon'])
        second=habitat.build_forecast([],[],now,avoid=(origin,),origin=origin)
        self.assertTrue(second['originSnapped'])
        self.assertGreater(second['skippedCells'],0)
        distances=habitat.water_distances(tuple(habitat.nearest_cell(*origin)[:2]))
        self.assertTrue(all(distances[tuple(habitat.nearest_cell(a['lat'],a['lon'])[:2])]>9.8 for a in second['areas']))
        self.assertTrue(all(a['travelFromMinutes'] is not None for a in second['areas']))
        self.assertNotEqual(first['areas'][0]['lat'],second['areas'][0]['lat'])

    def test_search_inputs_reject_nan_and_excess_routes(self):
        for query in ({'from':['nan,20']},{'avoid':['70,20|'*7]}):
            with self.assertRaises(ValueError):habitat.parse_search_options(query)

    def test_future_time_and_species_do_not_invent_observations(self):
        now=datetime(2026,1,31,23,tzinfo=timezone.utc)
        orca=habitat.science_score(70.02,21.65,now,'orca')[0]
        humpback=habitat.science_score(70.02,21.65,now,'humpback')[0]
        self.assertGreater(orca,humpback)
        self.assertEqual(habitat.available_sources(datetime(2024,1,1,tzinfo=timezone.utc)),[])

    def test_forecast_cache_keeps_observation_windows_separate(self):
        now=datetime(2026,11,5,tzinfo=timezone.utc)
        habitat._CACHE.clear()
        with patch.object(habitat,'build_forecast',side_effect=[{'window':1},{'window':14}]) as build:
            first=habitat.cached_forecast([],[],now,0,'both','1')
            self.assertEqual(first,habitat.cached_forecast([],[],now,0,'both','1'))
            second=habitat.cached_forecast([],[],now,0,'both','14')
            self.assertNotEqual(first,second)
            self.assertEqual(build.call_count,2)
        habitat._CACHE.clear()
