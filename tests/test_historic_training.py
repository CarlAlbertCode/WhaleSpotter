import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run
import train_historic


class HistoricTrainingTest(unittest.TestCase):
    def test_tour_stop_becomes_one_positive_visited_cell(self):
        mmsi, boat = 990000101, 'Example boat'
        rows = []
        for day, speed in ((1, 1.0), (2, 10.0)):
            start = datetime(2026, 1, day, 12, tzinfo=timezone.utc)
            for minute in range(16):
                when = (start + timedelta(minutes=minute)).isoformat().replace('+00:00', 'Z')
                rows.append((mmsi, when, 70.1, 21.5, speed, boat,
                             'whale', 'Kystdatahuset historical AIS'))
        with tempfile.TemporaryDirectory() as directory, patch.object(
                run, 'DB', Path(directory) / 'positions.sqlite3'):
            run.store(rows)
            samples, counts = train_historic.make_samples()
        self.assertEqual(len(samples), 2)
        self.assertEqual([label for _, _, label in samples], [1, 0])
        self.assertEqual(counts['encounterProxies'], 1)


if __name__ == '__main__':
    unittest.main()
