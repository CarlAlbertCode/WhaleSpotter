import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run


class RecencyTest(unittest.TestCase):
    def test_two_week_context_keeps_old_tracks_out_of_current_features(self):
        now = datetime(2026, 11, 4, 12, tzinfo=timezone.utc)
        rows = []
        for age_days in (0, 8, 13, 15):
            start = now - timedelta(days=age_days, hours=3)
            for minute in range(12):
                ts = (start+timedelta(minutes=minute)).isoformat().replace('+00:00', 'Z')
                rows.append((123456789, ts, 70.1, 21.7, 0.7, 'Checked tour',
                             'whale', 'Kystdatahuset historical AIS'))
        with tempfile.TemporaryDirectory() as directory, patch.object(
                run, 'DB', Path(directory) / 'positions.sqlite3'), patch.object(
                run, 'fleet', return_value={'123456789': {'name': 'Checked tour'}}):
            run.store(rows)
            result = run.recent_tour_context((70.1, 21.7), now)
        self.assertEqual(result['tour_encounter_proxies_24h'], 1)
        self.assertEqual(result['tour_encounter_proxies_7d'], 1)
        self.assertEqual(result['tour_encounter_proxies_14d'], 3)
        self.assertEqual(result['tour_search_days_14d'], 3)


if __name__ == '__main__':
    unittest.main()
