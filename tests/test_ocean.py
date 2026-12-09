import io
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run


class Response(io.BytesIO):
    def __init__(self, content, expires):
        super().__init__(content)
        self.headers = {'Expires': expires, 'Last-Modified': 'Wed, 04 Nov 2026 12:00:00 GMT'}

    def __enter__(self): return self
    def __exit__(self, *args): self.close()


class OceanTest(unittest.TestCase):
    def test_fixed_area_cache_and_snapped_model_point(self):
        model = {'geometry': {'coordinates':[21.66,70.06]},
                 'properties': {'meta':{'updated_at':'2026-11-04T12:00:00Z'},
                                'timeseries':[{'time':'2026-11-04T13:00:00Z',
                                               'data':{'instant':{'details':{
                                                   'sea_surface_wave_height':1.5,
                                                   'sea_water_speed':0.2,
                                                   'sea_water_temperature':8.5}}}}]}}
        expires = format_datetime(datetime.now(timezone.utc)+timedelta(hours=2), usegmt=True)
        with tempfile.TemporaryDirectory() as directory, patch.object(run,'OCEAN_CACHE',Path(directory)):
            with patch.object(run.urllib.request,'urlopen',return_value=Response(json.dumps(model).encode(),expires)) as fetch:
                first = run.ocean_forecast('kvaenangen')
                second = run.ocean_forecast('kvaenangen')
            self.assertEqual(fetch.call_count,1)
            self.assertEqual(first['hours'][0]['waterTempC'],8.5)
            self.assertGreater(first['modelDistanceKm'],1)
            self.assertEqual(second['source'],'MET Norway Oceanforecast 2.0')
        with self.assertRaises(ValueError): run.ocean_forecast('arbitrary-location')
