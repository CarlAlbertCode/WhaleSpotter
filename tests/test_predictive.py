import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import predictive_model
import run


def utc(value):
    return value.isoformat().replace('+00:00','Z')


class PredictionTest(unittest.TestCase):
    def test_untrained_model_does_not_publish_whale_probability(self):
        status = predictive_model.readiness([])
        self.assertFalse(status['validated'])
        self.assertFalse(status['whalePresenceProbability'])

    def test_future_tour_stop_becomes_proxy_label_not_whale_sighting(self):
        issued = datetime(2026, 11, 2, 0, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as directory, patch.object(run,'DB',Path(directory)/'test.sqlite3'):
            with run.connect() as con:
                for area in ('kvaenangen','skjervoy','tromso'):
                    con.execute('''INSERT INTO forecast_samples
                        (issued_at,area,horizon_hours,features_json) VALUES(?,?,?,?)''',
                        (utc(issued),area,6,json.dumps({'test':True})))
            points=[]
            for i in range(6):
                points.append((990000101,utc(issued+timedelta(hours=1,minutes=2*i)),
                               70.1,21.7,0.7,'TEST BOAT','whale','Test'))
            for i in range(6):
                points.append((990000107,utc(issued+timedelta(hours=1,minutes=3*i)),
                               70.06,21.13,10.0,'TRANSIT BOAT','whale','Test'))
            run.store(points)
            with patch.object(run,'fleet',return_value={
                '990000101':{'name':'TEST BOAT'},
                '990000107':{'name':'TRANSIT BOAT'}}):
                self.assertEqual(run.label_finished_forecasts(),3)
            with run.connect() as con:
                labels=dict(con.execute('SELECT area,target FROM forecast_samples'))
            self.assertEqual(labels,{'kvaenangen':1,'skjervoy':0,'tromso':-1})
