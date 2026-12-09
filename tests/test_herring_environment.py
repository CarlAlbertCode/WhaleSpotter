import unittest
from unittest.mock import patch
from datetime import datetime,timezone,timedelta
import herring_environment as outer
NOW=datetime(2026,11,13,12,tzinfo=timezone.utc)

class OuterEnvironmentTest(unittest.TestCase):
    def test_surface_and_deep_current_keep_units_and_forecast_time(self):
        snap={'retrievedAt':NOW.isoformat(),'sampleSpacingM':3200,'times':[NOW.isoformat(),(NOW+timedelta(hours=3)).isoformat()],
              'fields':{'temperature':[5.,4.,7.,6.],'u_eastward':[.1,-.1,.3,-.3],'v_northward':[.2,-.2,.4,-.4]}}
        with patch.object(outer,'snapshot',return_value=snap),patch.object(outer,'grid',return_value={'width':1,'height':1,'sampleSpacingM':3200}),patch.object(outer,'mapping',return_value={(0,0):(0,0)}):
            values=outer.fields(NOW+timedelta(hours=1.5),NOW)[(0,0)]
            self.assertAlmostEqual(values['currentEast'],.2);self.assertAlmostEqual(values['currentEast50m'],-.2)
            self.assertEqual(values['temperature'],6);self.assertTrue(values['environmentEstimated'])
            self.assertEqual(outer.fields(NOW+timedelta(days=4),NOW),{})
