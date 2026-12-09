"""One local prediction worker: latest slider choice wins, with observable progress."""
import threading
import time
import uuid
from datetime import datetime, timezone


class Superseded(Exception):
    pass


class ForecastJobs:
    def __init__(self, calculate):
        self.calculate = calculate
        self.condition = threading.Condition()
        self.jobs = {}
        self.pending = None
        self.active = None
        self.worker = None

    def request(self, options, revision, force=False):
        with self.condition:
            for job in reversed(list(self.jobs.values())):
                if job['options'] == options and not force and not job.get('cancel'):
                    if job['state'] in ('queued', 'running') or (job['state'] == 'ready' and job['revision'] == revision and 'result' in job):
                        return self._status(job)
            for job in self.jobs.values():
                if job['state'] in ('queued', 'running'):
                    job['cancel'] = True
                    if job['state'] == 'queued': job['state'] = 'superseded'
            ident = uuid.uuid4().hex
            job = dict(id=ident, options=options, revision=revision, state='queued', stage='queued',
                       created=time.monotonic(), changed=time.monotonic(), done=0, total=0)
            self.jobs[ident] = job
            self.pending = ident
            while len(self.jobs) > 8:
                oldest = next(k for k in self.jobs if k != self.active and k != self.pending)
                del self.jobs[oldest]
            if not self.worker or not self.worker.is_alive():
                self.worker = threading.Thread(target=self._run, name='WhaleForecast', daemon=True)
                self.worker.start()
            self.condition.notify_all()
            return self._status(job)

    def _status(self, job):
        now = time.monotonic()
        return {k:job[k] for k in ('id','state','stage','done','total','completedAt','error') if k in job} | {
            'elapsedSeconds': round(job.get('finished', now)-job['created'], 1),
            'progressAgeSeconds': round(now-job['changed'], 1), 'options': job['options']}

    def status(self, ident, result=False):
        with self.condition:
            job = self.jobs.get(ident)
            if job is None: return None
            status = self._status(job)
            if result and job['state'] == 'ready':
                if 'result' not in job: return None
                status['result'] = job['result']
            return status

    def _run(self):
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.pending is not None)
                ident = self.active = self.pending
                self.pending = None
                job = self.jobs[ident]
                job.update(state='running', stage='observations', changed=time.monotonic())
            def progress(stage, done=0, total=0):
                with self.condition:
                    if job.get('cancel'): raise Superseded()
                    job.update(stage=stage, done=done, total=total, changed=time.monotonic())
            try:
                result = self.calculate(job['options'], progress)
                progress('ready')
                with self.condition:
                    for previous in self.jobs.values(): previous.pop('result', None)
                    job.update(state='ready', result=result, finished=time.monotonic(),
                               completedAt=datetime.now(timezone.utc).isoformat())
            except Superseded:
                with self.condition: job.update(state='superseded', finished=time.monotonic())
            except Exception as exc:
                print('[FORECAST]', type(exc).__name__, str(exc)[:160])
                with self.condition: job.update(state='error', error=type(exc).__name__, finished=time.monotonic())
            finally:
                with self.condition: self.active = None


def calculate(options, progress):
    import run, habitat
    progress('observations')
    result = run.query_analysis(options['window'], options['horizon'])
    if options.get('bounds'):
        import norway_forecast
        result['heatmap'] = norway_forecast.forecast(options['bounds'],result['searchAreas'],result['events'],
            datetime.now(timezone.utc),options['horizon'],options['species'],progress=progress)
        if options['horizon']==0 and result['heatmap'].get('cells'):
            import gzip,json
            try:
                target=habitat.DATA/'heatmap_preview.new'
                with gzip.open(target,'wt',compresslevel=1) as f:json.dump(result['heatmap'],f,separators=(',',':'),allow_nan=False)
                target.replace(habitat.DATA/'heatmap_preview.bin')
            except OSError:pass
    else:
        result['heatmap'] = habitat.cached_forecast(result['searchAreas'], result['events'],
            datetime.now(timezone.utc), options['horizon'], options['species'], options['window'],
            tuple(map(tuple, options.get('avoid', []))), tuple(options['origin']) if options.get('origin') else None,
            progress=progress)
    result['searchAreas'] = result['heatmap']['areas']
    run.FORECAST_READY.set()
    return result


def revision():
    import run, habitat
    names = ('environment_latest.bin','wave_latest.bin','environment_model.json','habitat_transfer_model.json',
             'herring_latest.json','herring_environment.bin','gfw_latest.json','gfw_settings.json')
    stamps = tuple((habitat.DATA/name).stat().st_mtime_ns if (habitat.DATA/name).exists() else 0 for name in names)
    with run.connect() as con: version = con.execute('SELECT MAX(rowid) FROM positions').fetchone()[0]
    return (int(time.time()//300), stamps, version, repr(run.read_sightings()))


jobs = ForecastJobs(calculate)
