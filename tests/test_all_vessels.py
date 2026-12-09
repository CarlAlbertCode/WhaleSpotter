import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
import run


class AllVesselsTest(unittest.TestCase):
    def test_unknown_type_and_old_exclusions_do_not_hide_boats(self):
        feature = {'geometry':{'coordinates':[21.5,70.2]}, 'properties':{
            'mmsi':257000001,'ship_name':'TEST','ship_type':'unknown','speed':0,
            'date_time_utc':'2026-11-05T10:00:00Z'}}
        with patch.object(run,'candidate_score',side_effect=AssertionError('No role scoring')):
            vessels, rows = run.parse_live_features({'features':[feature]}, {}, {257000001})
        self.assertEqual(len(vessels),1)
        self.assertEqual(vessels[0]['kind'],'vessel')
        self.assertNotIn('candidateScore',vessels[0])

    def test_stationary_boat_at_mapped_harbor_has_no_encounter(self):
        lat,lon=70.2,21.5
        key=(run.math.floor(lat/.02),run.math.floor(lon/.06))
        start=datetime(2026,11,5,10,tzinfo=timezone.utc)
        rows=[(257000001,(start+timedelta(minutes=i*2)).isoformat(),lat,lon,.1,'TEST') for i in range(10)]
        with patch.object(run,'HARBOR_INDEX',{key:[(lat,lon)]}):
            self.assertTrue(run.near_harbor(lat,lon))
            self.assertEqual(run.events_from_points(rows,None),[])
        with patch.object(run,'HARBOR_INDEX',{}):
            self.assertTrue(run.events_from_points(rows,None))
