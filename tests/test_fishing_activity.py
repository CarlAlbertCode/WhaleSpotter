import io,json,tempfile,unittest,zipfile
from datetime import datetime,timezone,timedelta
from pathlib import Path
from unittest.mock import patch
import fishing_activity as fishing
NOW=datetime(2026,11,13,12,tzinfo=timezone.utc)

class FishingActivityTest(unittest.TestCase):
    def test_request_is_bounded_delayed_grid_not_unsupported_vessel_group(self):
        url,body,start,end=fishing.payload(NOW)
        self.assertIn('group-by=GEARTYPE',url);self.assertIn('spatial-aggregation=false',url)
        self.assertEqual((end-start).days,14);self.assertGreaterEqual((NOW-end).days,4)
        geo=json.loads(body)['geojson'];self.assertEqual(geo['features'][0]['geometry']['type'],'Polygon')

    def test_zip_csv_dates_coordinates_and_values(self):
        start=NOW-timedelta(days=18);end=NOW-timedelta(days=4)
        csv='lat,lon,date,hours,geartype\n70.01,21.03,2026-11-07,2.5,purse_seines\n70.01,21.03,2026-11-07,1.5,purse_seines\n70,21,2026-11-13,100,trawlers\n7001,2103,2026-11-07,4,trawlers\n70,21,2026-11-07,nan,trawlers\n'
        output=io.BytesIO()
        with zipfile.ZipFile(output,'w') as z:z.writestr('report.csv',csv);z.writestr('caveats.txt','context')
        rows=fishing.parse(output.getvalue(),start,end)
        self.assertEqual(len(rows),1);self.assertEqual(rows[0]['hours'],4.)
        self.assertEqual(rows[0]['gear'],'purse_seines')

    def test_official_report_headers_with_spaces(self):
        raw=b'Lat,Lon,Time Range,geartype,Vessel IDs,Apparent Fishing Hours\n70.01,21.03,2026-11-07,purse_seines,2,2.5\n'
        rows=fishing.parse(raw,NOW-timedelta(days=18),NOW-timedelta(days=4))
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['hours'],2.5)
        self.assertEqual(rows[0]['date'],'2026-11-07')

    def test_incomplete_and_unknown_format_fail_without_empty_success(self):
        for raw in [b'{"entries":[],"total":50}',b'error: provider unavailable',b'{"error":"unauthorized"}']:
            with self.assertRaises(ValueError):fishing.parse(raw,NOW-timedelta(days=20),NOW)

    def test_no_token_means_no_network_and_no_paid_fallback(self):
        with patch.object(fishing,'token',return_value=''),patch('urllib.request.urlopen') as request:
            self.assertEqual(fishing.fetch(NOW)['status'],'not connected');request.assert_not_called()

    def test_backoff_persists_and_does_not_retry_during_map_reads(self):
        with tempfile.TemporaryDirectory() as d,patch.object(fishing,'DATA',Path(d)),patch.dict('os.environ',{},clear=True):
            fishing.save_settings({'token':'synthetic-test-token','useAllowed':True})
            fishing.write('gfw_status.json',{'status':'temporarily unavailable','nextAttempt':NOW.timestamp()+10000})
            with patch('urllib.request.urlopen') as request:
                fishing.fetch(NOW);fishing.map_data(NOW);request.assert_not_called()
            self.assertNotIn('token',json.dumps(fishing.status()))
            self.assertEqual(fishing.retry_time({'Retry-After':'172800'},NOW),NOW.timestamp()+172800)

    def test_first_seen_prevents_past_training_and_disconnect_stops_support(self):
        with tempfile.TemporaryDirectory() as d,patch.object(fishing,'DATA',Path(d)),patch.dict('os.environ',{},clear=True):
            fishing.save_settings({'token':'synthetic-test-token','useAllowed':True})
            fishing.write('gfw_latest.json',{'retrievedAt':NOW.isoformat(),'cells':[{'lat':70,'lon':21,'date':'2026-11-07','hours':4}]})
            self.assertEqual(fishing.active(NOW-timedelta(hours=1)),[])
            self.assertEqual(len(fishing.active(NOW)),1)
            fishing.save_settings({'disconnect':True})
            self.assertEqual(fishing.active(NOW),[])

    def test_harbors_excluded_from_inference_and_effort_bounded(self):
        rows=[({'lat':70,'lon':21,'hours':100},4),({'lat':70.1,'lon':21,'hours':1000},4)]
        with patch.object(fishing,'active',return_value=rows),patch('run.near_harbor',side_effect=lambda a,b:a==70),patch('run.in_tromso_exclusion',return_value=False):
            support=fishing.support(NOW)
        self.assertNotIn((7000,2100),support);self.assertTrue(0<support[(7010,2100)]<=1)

    def test_rate_limit_retains_cache_and_honors_provider_retry(self):
        import urllib.error
        with tempfile.TemporaryDirectory() as d,patch.object(fishing,'DATA',Path(d)),patch.dict('os.environ',{},clear=True):
            fishing.save_settings({'token':'synthetic-test-token','useAllowed':True})
            fishing.write('gfw_latest.json',{'retrievedAt':NOW.isoformat(),'cells':[]})
            saved=(Path(d)/'gfw_latest.json').read_bytes()
            error=urllib.error.HTTPError(fishing.ENDPOINT,429,'rate limited',{'Retry-After':'172800'},None)
            with patch('urllib.request.urlopen',side_effect=error) as request:
                result=fishing.fetch(NOW);fishing.fetch(NOW+timedelta(hours=1))
                self.assertEqual(request.call_count,1)
            self.assertEqual(result['nextAttempt'],NOW.timestamp()+172800)
            self.assertEqual((Path(d)/'gfw_latest.json').read_bytes(),saved)
