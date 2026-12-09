import tempfile
import unittest
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run


def utc(dt):
    return dt.isoformat().replace('+00:00', 'Z')


class SearchPriorityTest(unittest.TestCase):
    def test_fishing_in_harbor_or_transit_is_not_prey_activity(self):
        now = datetime.now(timezone.utc)
        for lat,lon,speed in [(70.032,20.970,2),(70.2,21.6,12),(70.2,21.6,0)]:
            rows = [(m,utc(now),lat,lon,speed,'FISH','fishing') for m in (1,2)]
            self.assertEqual(run.rank_search_areas(rows,[],[],[],[],now=now),[])

    def test_checked_boat_stop_is_strong_proxy_but_keeps_source_label(self):
        now = datetime.now(timezone.utc)
        points = [(990000101, utc(now-timedelta(minutes=18-i*2)),
                   70.09, 21.35, 0.8, 'CHECKED TOUR') for i in range(6)]
        events = run.events_from_points(points, {'990000101': {'name':'CHECKED TOUR'}})
        self.assertEqual(len(events), 1)
        self.assertTrue(events[0]['encounterProxy'])
        ranked = run.rank_search_areas([], events, [], [], [], now=now)
        self.assertEqual(ranked[0]['encounterProxyVessels'], 1)
        self.assertGreaterEqual(ranked[0]['score'], 33)
        self.assertIn('not predicted whale probability', ranked[0]['evidenceType'])

    def test_whale_report_creates_area_without_ais(self):
        now = datetime.now(timezone.utc)
        reports = [{'lat':70.09, 'lon':21.35, 'time':utc(now-timedelta(minutes=1))}]
        ranked = run.rank_search_areas([], [], [], [], reports, now=now)
        self.assertEqual(ranked[0]['kind'], 'whale report')
        self.assertEqual(ranked[0]['whaleReports'], 1)

    def test_priority_snapshots_keep_original_scores_and_limit_frequency(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(run, 'DB', Path(directory) / 'positions.sqlite3'):
            captured = datetime(2026, 11, 4, 14, 0, tzinfo=timezone.utc)
            with patch.object(run, 'query_analysis', return_value={'searchAreas':[{'score':27,'lat':70.1,'lon':21.3}]}) as analysis:
                self.assertTrue(run.store_priority_snapshot(captured, 'Test AIS'))
                self.assertFalse(run.store_priority_snapshot(captured + timedelta(minutes=10), 'Test AIS'))
                self.assertTrue(run.store_priority_snapshot(captured + timedelta(minutes=16), 'Test AIS'))
            self.assertEqual(analysis.call_count, 2)
            with run.connect() as con:
                rows = con.execute('SELECT generated_at, evidence_type, areas_json FROM priority_snapshots ORDER BY generated_at').fetchall()
            self.assertEqual(len(rows), 2)
            self.assertIn('not whale presence', rows[0][1])
            self.assertEqual(json.loads(rows[0][2])[0]['score'], 27)

    def test_passenger_activity_is_inferred_not_verified(self):
        with tempfile.TemporaryDirectory() as directory:
            old_db = run.DB
            run.DB = Path(directory) / 'positions.sqlite3'
            try:
                start = datetime.now(timezone.utc) - timedelta(minutes=32)
                rows = []
                for i in range(12):
                    ts = utc(start + timedelta(minutes=2 * i))
                    rows.append((257888001, ts, 70.09, 21.35 + i * .00002,
                                 3.0, 'PASSENGER TEST', 'candidate', 'Test'))
                run.store(rows)
                with run.connect() as con:
                    con.execute('INSERT INTO vessel_meta VALUES (?,?,?,?,?)',
                                (257888001, 60, 25, 'PASSENGER TEST', rows[-1][1]))
                inferred = run.infer_tour_registry([r[:7] for r in rows])
                self.assertIn('257888001', inferred)
                self.assertTrue(inferred['257888001']['inferred'])
                analysis = run.query_analysis('1')
                self.assertTrue(analysis['events'])
                self.assertEqual(analysis['inferredEvents'],[])
                self.assertTrue(all(a['inferredTourVessels']==0 for a in analysis['searchAreas']))
            finally:
                run.DB = old_db

    def test_two_fishing_vessels_rank_without_claiming_herring(self):
        now = datetime(2026, 11, 4, 14, 0, tzinfo=timezone.utc)
        rows = [(257888001, utc(now - timedelta(minutes=10)), 70.09, 21.35,
                 2.5, 'FISHING A', 'fishing'),
                (257888002, utc(now - timedelta(minutes=8)), 70.091, 21.351,
                 1.4, 'FISHING B', 'fishing')]
        areas = run.rank_search_areas(rows, [], [], [], [], now=now)
        self.assertTrue(areas)
        self.assertEqual(areas[0]['fishingVessels'], 2)
        self.assertLessEqual(areas[0]['score'], 40)
        self.assertIn('not predicted whale probability', areas[0]['evidenceType'])
        self.assertEqual(areas[0]['herringReports'], 0)

    def test_reviewed_tour_with_fishing_has_stronger_signal(self):
        now = datetime(2026, 11, 4, 14, 0, tzinfo=timezone.utc)
        event = {'mmsi': 990000101, 'vessel': 'EXAMPLE A', 'day': '2026-11-04',
                 'time': '13:50', 'lat': 70.09, 'lon': 21.35,
                 'minutes': 12, 'speed': 3.0, 'radiusKm': .2}
        fishing = [(257888002, utc(now - timedelta(minutes=8)), 70.09, 21.352,
                    2.0, 'FISHING', 'fishing')]
        with_fishing = run.rank_search_areas(fishing, [event], [], [], [], now=now)
        without_fishing = run.rank_search_areas([], [event], [], [], [], now=now)
        self.assertGreater(with_fishing[0]['score'], without_fishing[0]['score'])
        self.assertEqual(with_fishing[0]['reviewedTourVessels'], 1)

    def test_old_activity_is_not_presented_as_current(self):
        now = datetime(2026, 11, 4, 14, 0, tzinfo=timezone.utc)
        old = [(257888001, utc(now - timedelta(days=3)), 70.09, 21.35,
                2.0, 'OLD FISHING', 'fishing'),
               (257888002, utc(now - timedelta(days=3)), 70.091, 21.351,
                1.0, 'OLD FISHING B', 'fishing')]
        self.assertEqual(run.rank_search_areas(old, [], [], [], [], now=now), [])

    def test_cargo_category_does_not_become_tour_candidate(self):
        self.assertNotIn(70, run.CANDIDATE_TYPES)
        self.assertIn(60, run.CANDIDATE_TYPES)

    def test_tromso_island_activity_is_not_a_search_area(self):
        now = datetime(2026, 11, 4, 14, 0, tzinfo=timezone.utc)
        points = [(990000101, utc(now-timedelta(minutes=18-i*2)),
                   69.70, 18.95, 0.8, 'TOUR') for i in range(6)]
        self.assertEqual(run.events_from_points(points, {'990000101': {'name':'TOUR'}}), [])
        fishing = [(257888001, utc(now-timedelta(minutes=10)), 69.70, 18.95,
                    1.0, 'FISHING A', 'fishing'),
                   (257888002, utc(now-timedelta(minutes=8)), 69.701, 18.951,
                    1.0, 'FISHING B', 'fishing')]
        report = [{'lat':69.70, 'lon':18.95, 'time':utc(now)}]
        self.assertEqual(run.rank_search_areas(fishing, [], [], [], report, now=now), [])

    def test_modelled_area_can_rank_without_current_boats(self):
        now = datetime.now(timezone.utc)
        artifact = {'generatedAt':utc(now), 'evaluation':{'validated':True},
                    'candidateAreas':[{'lat':70.2,'lon':21.6,'modelScore':43.2,
                                       'priorEncounters14d':0}]}
        with tempfile.TemporaryDirectory() as directory, patch.object(run, 'DATA', Path(directory)):
            (Path(directory)/'historic_spatial_model.json').write_text(json.dumps(artifact))
            areas = run.merge_model_areas([], now=now)
        self.assertEqual(len(areas), 1)
        self.assertEqual(areas[0]['kind'], 'model habitat')
        self.assertEqual(areas[0]['score'], 43)
        self.assertEqual(areas[0]['encounterProxyVessels'], 0)
        self.assertIn('not verified whale presence', areas[0]['evidenceType'])

    def test_future_ranking_uses_model_score_without_heuristic_blending(self):
        now = datetime.now(timezone.utc)
        candidate = {'lat':70.2,'lon':21.6,'modelScore':43.2,'priorEncounters14d':0}
        artifact = {'generatedAt':utc(now),'evaluation':{'validated':True},
                    'candidateAreas':[candidate],
                    'forecastAreas':{'18':[dict(candidate,modelScore=17.2)]}}
        live = [{'lat':70.2,'lon':21.6,'score':85,'ageHours':1,'reasons':[]}]
        with tempfile.TemporaryDirectory() as directory, patch.object(run,'DATA',Path(directory)):
            (Path(directory)/'historic_spatial_model.json').write_text(json.dumps(artifact))
            areas = run.merge_model_areas(live,now=now,horizon=18)
        self.assertEqual(areas[0]['score'],17)
        self.assertEqual(areas[0]['activityScore'],85)
        self.assertIn(49, run.CANDIDATE_TYPES)


if __name__ == '__main__':
    unittest.main()
