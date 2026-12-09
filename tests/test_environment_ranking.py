import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import run


class EnvironmentRankingTest(unittest.TestCase):
    def test_selected_hour_uses_forecast_not_current_weather(self):
        now = datetime(2026, 11, 5, 12, tzinfo=timezone.utc)
        features = {key: 0 for key in run.predictive_model.FEATURES}
        database = MagicMock()
        database.__enter__.return_value.execute.return_value.fetchone.return_value = (now.isoformat(), json.dumps(features))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            model = root / 'model.json'
            model.write_text(json.dumps({'behaviorOnly':True,'trainedAt':now.isoformat(), 'status':{'validated':True}, 'model':{}}))
            (root / 'test.json').write_text(json.dumps({'model':{'properties':{'meta':{'updated_at':now.isoformat()}}}}))
            ocean = {'modelDistanceKm':1, 'hours':[
                {'time':'2026-11-05T12:00:00Z','waveHeightM':1,'currentSpeedMs':.2,'currentDirectionDeg':90,'waterTempC':7},
                {'time':'2026-11-05T18:00:00Z','waveHeightM':3,'currentSpeedMs':.4,'currentDirectionDeg':180,'waterTempC':6}]}
            areas = [{'lat':70.1,'lon':21.3,'score':20,'reasons':[]},
                     {'lat':71,'lon':23,'score':30,'reasons':[]}]
            with patch.object(run,'ENCOUNTER_MODEL_FILE',model), patch.object(run,'OCEAN_CACHE',root), patch.object(run,'OCEAN_POINTS',{'test':(70.1,21.3)}), patch.object(run,'connect',return_value=database), patch.object(run,'ocean_summary',return_value=ocean), patch.object(run.predictive_model,'predict',return_value=.75) as predict:
                run.apply_environment_forecasts(areas,now,6)
                self.assertEqual(predict.call_args.args[1]['wave_height_m'],3)
                self.assertEqual(areas[0]['score'],75)
                self.assertTrue(areas[0]['environmentUsed'])
                self.assertEqual(areas[1]['score'],30)
                predict.reset_mock()
                run.apply_environment_forecasts(areas,now,24)
                predict.assert_not_called()
