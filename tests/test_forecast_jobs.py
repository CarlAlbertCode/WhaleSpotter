import threading,time,unittest
from forecast_jobs import ForecastJobs

class ForecastJobTest(unittest.TestCase):
    def until(self,fn):
        deadline=time.monotonic()+3
        while time.monotonic()<deadline:
            value=fn()
            if value:return value
            time.sleep(.005)
        self.fail('Worker did not reach the expected state')

    def test_latest_choice_cancels_old_work_and_status_stays_responsive(self):
        entered=threading.Event();release=threading.Event();calls=[]
        def calculate(options,progress):
            calls.append(options)
            if options==0:
                entered.set();release.wait(2);progress('cells',1,10)
            progress('cells',10,10)
            return {'value':options}
        jobs=ForecastJobs(calculate)
        first=jobs.request(0,'a');self.assertTrue(entered.wait(1))
        self.assertEqual(jobs.status(first['id'])['state'],'running')
        self.assertEqual(jobs.request(0,'new observations')['id'],first['id'])
        skipped=jobs.request(1,'a');latest=jobs.request(2,'a')
        self.assertEqual(jobs.status(skipped['id'])['state'],'superseded')
        release.set()
        self.until(lambda:jobs.status(latest['id'])['state']=='ready')
        self.assertEqual(calls,[0,2]);self.assertEqual(jobs.status(first['id'])['state'],'superseded')
        self.assertEqual(jobs.status(latest['id'],True)['result'],{'value':2})
        self.assertEqual(jobs.request(2,'a')['id'],latest['id'])
        self.assertNotEqual(jobs.request(2,'b')['id'],latest['id'])

    def test_errors_are_visible_and_retry_can_finish(self):
        calls=[]
        def calculate(options,progress):
            calls.append(options)
            if len(calls)==1:raise ValueError('synthetic failure')
            return {'ok':True}
        jobs=ForecastJobs(calculate);first=jobs.request('same','a')
        self.until(lambda:jobs.status(first['id'])['state']=='error')
        self.assertEqual(jobs.status(first['id'])['error'],'ValueError')
        retry=jobs.request('same','a',True)
        self.until(lambda:jobs.status(retry['id'])['state']=='ready')
        self.assertNotEqual(first['id'],retry['id'])
        self.assertIsNone(jobs.status('missing'))

    def test_only_one_finished_result_retained(self):
        jobs=ForecastJobs(lambda options,progress:{'value':options})
        old=jobs.request(1,'a');self.until(lambda:jobs.status(old['id'])['state']=='ready')
        new=jobs.request(2,'b');self.until(lambda:jobs.status(new['id'])['state']=='ready')
        self.assertIsNone(jobs.status(old['id'],True))
        self.assertNotIn('result',jobs.status(new['id']))
