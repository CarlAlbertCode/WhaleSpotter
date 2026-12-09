"""Freeze regional habitat forecasts before future AIS outcomes, then validate.

Unvisited water is censored. The target is vessel behavior, never whale truth.
"""
import json,math,sqlite3,threading,calendar
from datetime import datetime,timezone,timedelta
from functools import lru_cache
from pathlib import Path
import environment,habitat,habitat_transfer,predictive_model
DATA=Path(__file__).resolve().parent/'data'
_LOCK=threading.Lock()
PHYSICAL=('temperature','salinity','currentEast','currentNorth','temperature50m',
          'salinity50m','thermalStratification','temperatureFront','convergence','windSpeed','waveHeight','wavePeriod','waveSpeed','waveSteepness','waveEnergyFlux','waveEstimated','environmentEstimated','estimateDistanceKm')
NEW_PHYSICAL=('salinityFront','salinityStratification','currentShear','vorticity','strain',
              'temperatureChange3h','salinityChange3h','currentChange3h','solarElevation','currentEast50m','currentNorth50m',
              'herringSeasonalSupport','herringCatchSupport','herringMovementSpread','herringCatchAgeHours','herringIncomingSupport')
PHYSICAL+=NEW_PHYSICAL
TERRAIN=('logDepth','logRelief','logSlope','seaFraction','seasonSin','seasonCos','hourSin','hourCos')
NAMES=TERRAIN+PHYSICAL+tuple(k+'Missing' for k in PHYSICAL)


def connect():
    con=sqlite3.connect(DATA/'environment_learning.sqlite3',timeout=30)
    con.execute('PRAGMA journal_mode=WAL')
    con.execute("""CREATE TABLE IF NOT EXISTS samples(
        issued TEXT, cell TEXT, lat REAL, lon REAL, features TEXT, source TEXT, target INTEGER,
        PRIMARY KEY(issued,cell))""")
    con.execute('CREATE INDEX IF NOT EXISTS samples_cell_time ON samples(cell,issued)')
    con.execute('CREATE TABLE IF NOT EXISTS report_labels(issued TEXT,cell TEXT,report_time TEXT,PRIMARY KEY(issued,cell,report_time))')
    return con


def key(lat,lon):return math.floor(lat/.045),math.floor(lon/.13)


def features(c,values,at,now=None):
    depth,relief,slope,openness=habitat_transfer.terrain(c)
    angle=2*math.pi*at.timetuple().tm_yday/365.25;hour=2*math.pi*at.hour/24
    result=dict(zip(TERRAIN,(math.log1p(depth),math.log1p(relief),math.log1p(slope),openness,
                            math.sin(angle),math.cos(angle),math.sin(hour),math.cos(hour))))
    import wave_physics
    wave=wave_physics.at_cell(c,wave_physics.fields_at(at,now),values) if 'waveHeight' not in values else None
    values=dict(values,**(wave or {}))
    values['solarElevation']=solar_elevation(*habitat.coordinate(c),at)
    values.setdefault('environmentEstimated',False)
    values.setdefault('estimateDistanceKm',0.)
    for name in PHYSICAL:
        v=values.get(name);missing=v is None or not math.isfinite(v)
        result[name]=0. if missing else v;result[name+'Missing']=int(missing)
    return result


def solar_elevation(lat,lon,at):
    """NOAA solar calculator approximation, degrees above the horizon."""
    at=at.astimezone(timezone.utc);hour=at.hour+at.minute/60+at.second/3600
    gamma=2*math.pi/(366 if calendar.isleap(at.year) else 365)*(at.timetuple().tm_yday-1+(hour-12)/24)
    eq=229.18*(.000075+.001868*math.cos(gamma)-.032077*math.sin(gamma)-.014615*math.cos(2*gamma)-.040849*math.sin(2*gamma))
    dec=.006918-.399912*math.cos(gamma)+.070257*math.sin(gamma)-.006758*math.cos(2*gamma)+.000907*math.sin(2*gamma)-.002697*math.cos(3*gamma)+.00148*math.sin(3*gamma)
    angle=math.radians((hour*60+eq+4*lon)/4-180);latitude=math.radians(lat)
    return math.degrees(math.asin(max(-1,min(1,math.sin(latitude)*math.sin(dec)+math.cos(latitude)*math.cos(dec)*math.cos(angle)))))


@lru_cache(maxsize=1)
def representatives():
    groups={}
    for c in habitat.eligible_cells():
        lat,lon=habitat.coordinate(c);k=key(lat,lon)
        d=(lat/.045-k[0]-.5)**2+(lon/.13-k[1]-.5)**2
        if k not in groups or d<groups[k][0]:groups[k]=(d,c,lat,lon)
    return [(k,c,lat,lon) for k,(_,c,lat,lon) in groups.items()]


def capture(now=None):
    now=now or datetime.now(timezone.utc)
    if not _LOCK.acquire(blocking=False):return 0
    try:
        with connect() as con:
            latest=con.execute('SELECT MAX(issued) FROM samples').fetchone()[0]
            if latest and (now-datetime.fromisoformat(latest)).total_seconds()<3*3600:return 0
            fields=environment.water_fields(now+timedelta(hours=3),now)
            if not fields:return 0
            import herring
            prey=herring.forecast(now,3)
            source=json.dumps({'herringRetrievedAt':herring.read('herring_latest.json').get('retrievedAt'),'retrievedAt':environment.snapshot().get('retrievedAt'),
                               'forecastAt':(now+timedelta(hours=3)).isoformat(),'provider':'NorKyst v3 and WAM800 / wind-fetch estimate','waveRetrievedAt':__import__('wave_physics').snapshot().get('retrievedAt'),'featureSchema':4,'gfwRetrievedAt':__import__('fishing_activity').read('gfw_latest.json').get('retrievedAt'),'outerOceanRetrievedAt':__import__('herring_environment').snapshot().get('retrievedAt'),'sampleSpacingM':environment.grid()['sampleSpacingM'],'temporalInterpolation':True})
            rows=[]
            for k,c,lat,lon in representatives():
                values=fields.get((c[0],c[1]))
                if values is None:continue
                values=dict(values,**herring.features(prey.get((c[0],c[1]))))
                rows.append((now.isoformat(),json.dumps(k),lat,lon,json.dumps(features(c,values,now+timedelta(hours=3),now)),source,None))
            con.executemany('INSERT OR IGNORE INTO samples VALUES(?,?,?,?,?,?,?)',rows)
            # Censored rows carry no animal label; bound storage while keeping visited outcomes.
            con.execute('DELETE FROM samples WHERE target=-1 AND issued<?',((now-timedelta(days=30)).isoformat(),))
            return len(rows)
    finally:_LOCK.release()


def classify_visit(points,positive):
    by_vessel={}
    for mmsi,ts,*_ in points:by_vessel.setdefault(mmsi,[]).append(datetime.fromisoformat(ts.replace('Z','+00:00')))
    effort=any(len(times)>=4 and (max(times)-min(times)).total_seconds()>=600 for times in by_vessel.values())
    return int(positive) if effort else -1


def label_finished(now=None):
    import run
    now=now or datetime.now(timezone.utc);cut=(now-timedelta(days=4,hours=6)).isoformat()
    with connect() as con:
        dates=[r[0] for r in con.execute('SELECT DISTINCT issued FROM samples WHERE target IS NULL AND issued<=?',(cut,))]
        for issued in dates[:24]:
            start=datetime.fromisoformat(issued);end=start+timedelta(hours=6)
            with run.connect() as ais:
                points=ais.execute('SELECT mmsi,ts,lat,lon,speed,vessel FROM positions WHERE ts>=? AND ts<? ORDER BY mmsi,ts',
                    (start.isoformat().replace('+00:00','Z'),end.isoformat().replace('+00:00','Z'))).fetchall()
            points=[p for p in points if not run.near_harbor(p[2],p[3]) and not run.in_tromso_exclusion(p[2],p[3])]
            positives={key(e['lat'],e['lon']) for e in run.events_from_points(points,None) if e.get('encounterProxy')}
            grouped={}
            for p in points:grouped.setdefault(key(p[2],p[3]),[]).append(p)
            updates=[]
            for cell, in con.execute('SELECT cell FROM samples WHERE issued=? AND target IS NULL',(issued,)):
                k=tuple(json.loads(cell));updates.append((classify_visit(grouped.get(k,[]),k in positives),issued,cell))
            con.executemany('UPDATE samples SET target=? WHERE issued=? AND cell=?',updates)


def evaluate(rows):
    usable=[(when,cell,json.loads(raw),target) for when,cell,raw,target in rows if target in (0,1)]
    for _,_,f,_ in usable:
        for name in NEW_PHYSICAL:
            if name not in f:f[name]=0.;f[name+'Missing']=1
    usable=[r for r in usable if all(name in r[2] and math.isfinite(r[2][name]) for name in NAMES)]
    days=sorted({r[0][:10] for r in usable});positive=sum(r[3] for r in usable)
    report={'generatedAt':datetime.now(timezone.utc).isoformat(),'validated':False,
            'target':'later vessel stop/circle or a user whale report; not calibrated whale presence',
            'usable':len(usable),'positive':positive,'days':len(days),
            'pending':sum(r[3] is None for r in rows),'censored':sum(r[3]==-1 for r in rows)}
    if len(usable)<300 or positive<40 or len(usable)-positive<40 or len(days)<20:
        report['reason']='Collecting dated environmental forecasts and future visits (minimum 300 visits, 40 per class, 20 days).'
        return report
    cut=days[int(len(days)*.75)];boundary=datetime.fromisoformat(cut).replace(tzinfo=timezone.utc)
    training=[r for r in usable if datetime.fromisoformat(r[0])+timedelta(hours=6)<=boundary]
    testing=[r for r in usable if r[0][:10]>=cut]
    train=[(f,y) for _,_,f,y in training];test=[(f,y) for _,_,f,y in testing]
    if len(train)<100 or len({y for _,y in train})<2 or len(test)<40 or not 10<=sum(y for _,y in test)<=len(test)-10:
        report['reason']='Later-time test needs both outcomes.';return report
    train_days=sorted({t[:10] for t,_,_,_ in training});inner=train_days[int(len(train_days)*.7)]
    inner_boundary=datetime.fromisoformat(inner).replace(tzinfo=timezone.utc)
    fit_rows=[(f,y) for t,_,f,y in training if datetime.fromisoformat(t)+timedelta(hours=6)<=inner_boundary]
    held_rows=[(f,y) for t,_,f,y in training if t[:10]>=inner]
    kind='linear';selection={}
    if fit_rows and held_rows and len({y for _,y in fit_rows})==2:
        candidates={}
        for candidate in ('linear','boosted_trees'):
            candidate_model=predictive_model.fit_candidate(fit_rows,NAMES,candidate)
            candidates[candidate]=candidate_model
            selection[candidate]=predictive_model._brier([predictive_model.predict(candidate_model,f) for f,_ in held_rows],[y for _,y in held_rows])
        ensemble={'kind':'ensemble','models':list(candidates.values())}
        selection['ensemble']=predictive_model._brier([predictive_model.predict(ensemble,f) for f,_ in held_rows],[y for _,y in held_rows])
        choice=min(selection,key=selection.get)
        if selection[choice]+.001<selection['linear']:kind=choice
    report.update(modelKind=kind,innerBrier=selection,purgeHours=6,testVisits=len(test))
    model=predictive_model.fit_candidate(train,NAMES,kind);baseline=sum(y for _,y in train)/len(train)
    labels=[y for _,y in test];scores=[predictive_model.predict(model,f) for f,_ in test]
    brier=predictive_model._brier(scores,labels);base=predictive_model._brier([baseline]*len(test),labels)
    candidate_kind=kind;candidate_brier=brier
    if kind!='linear':
        reference=model['models'][0] if kind=='ensemble' else predictive_model._fit(train,NAMES)
        reference_scores=[predictive_model.predict(reference,f) for f,_ in test]
        reference_brier=predictive_model._brier(reference_scores,labels)
        report['linearReferenceBrier']=round(reference_brier,4)
        if brier+.001>=reference_brier:
            kind='linear';model=reference;scores=reference_scores;brier=reference_brier
    report.update(modelKind=kind,candidateKind=candidate_kind,candidateBrier=round(candidate_brier,4),nonlinearPromoted=kind!='linear')
    no_env=predictive_model.fit_candidate(train,TERRAIN,kind)
    ablation=predictive_model._brier([predictive_model.predict(no_env,f) for f,_ in test],labels)
    errors=[];bases=[];folds=0
    def fold(cell):
        y,x=json.loads(cell);return ((y//4)*31+x//4)%4
    for group in range(4):
        fit=[(f,y) for _,c,f,y in training if fold(c)!=group];held=[(f,y) for _,c,f,y in testing if fold(c)==group]
        if len(fit)<100 or len(held)<30 or len({y for _,y in held})<2:continue
        local=predictive_model.fit_candidate(fit,NAMES,kind);rate=sum(y for _,y in fit)/len(fit);folds+=1
        errors.extend((predictive_model.predict(local,f)-y)**2 for f,y in held);bases.extend((rate-y)**2 for _,y in held)
    spatial=sum(errors)/len(errors) if errors else 1.;spatial_base=sum(bases)/len(bases) if bases else 0.
    bins=[[(p,y) for p,y in zip(scores,labels) if i/5<=p<(i+1)/5] for i in range(5)]
    calibration=sum(abs(sum(p-y for p,y in group))/len(test) for group in bins if group)
    passed=brier+.005<base and brier+.002<ablation and folds==4 and spatial+.005<spatial_base and calibration<=.15
    report.update(validated=passed,brier=round(brier,4),baselineBrier=round(base,4),withoutEnvironmentBrier=round(ablation,4),
                  spatialBrier=round(spatial,4),spatialBaselineBrier=round(spatial_base,4),spatialFolds=folds,
                  calibrationError=round(calibration,4),testFrom=cut)
    report['reason']='Passed for vessel behavior only.' if passed else 'Time, area, calibration and environmental improvement gates did not all pass.'
    if passed:report['model']=predictive_model.fit_candidate([(f,y) for _,_,f,y in usable],NAMES,kind)
    return report


def train():
    apply_reports()
    with connect() as con:rows=con.execute('SELECT issued,cell,features,target FROM samples ORDER BY issued').fetchall()
    report=evaluate(rows);environment.write_json(DATA/'environment_model.json',report)
    return report


def active_model(now):
    report=environment.read_json(DATA/'environment_model.json')
    try:age=(now-datetime.fromisoformat(report['generatedAt'])).total_seconds()
    except (ValueError,KeyError):return None
    model=report.get('model') or {}
    return model if report.get('validated') and model.get('names')==list(NAMES) and 0<=age<=30*86400 else None


def apply_reports():
    """Positive reports label only forecasts already issued, with separate provenance."""
    import run
    with connect() as con:
        for report in run.read_sightings():
            try:
                when=datetime.fromisoformat(report['time'].replace('Z','+00:00'));lat,lon=report['lat'],report['lon']
                if run.near_harbor(lat,lon) or run.in_tromso_exclusion(lat,lon):continue
                cell=json.dumps(key(lat,lon))
            except (ValueError,KeyError,TypeError):continue
            samples=con.execute('SELECT issued FROM samples WHERE cell=? AND issued<? AND issued>=?',
                (cell,when.isoformat(),(when-timedelta(hours=6)).isoformat())).fetchall()
            for issued, in samples:
                con.execute('INSERT OR IGNORE INTO report_labels VALUES(?,?,?)',(issued,cell,when.isoformat()))
                con.execute('UPDATE samples SET target=1 WHERE issued=? AND cell=?',(issued,cell))

def train_if_due():
    now=datetime.now(timezone.utc);saved=environment.read_json(DATA/'environment_model.json')
    try:
        if (now-datetime.fromisoformat(saved['generatedAt'])).total_seconds()<3*3600:return
    except (ValueError,KeyError):pass
    return train()


def past_conditions(lat,lon,at,now):
    """Reuse already-frozen physical inputs for analogs after the rolling feed expires.

    This never inserts labels or reconstructs training inputs from today's ocean.
    """
    if not (DATA/'environment_learning.sqlite3').exists() or not 0<=(now-at).total_seconds()<=14*86400:return None
    with connect() as con:
        rows=con.execute('SELECT lat,lon,features,source FROM samples WHERE cell=? AND issued>=? AND issued<=? ORDER BY issued DESC LIMIT 5',
                         (json.dumps(key(lat,lon)),(at-timedelta(hours=5)).isoformat(),min(now,at).isoformat())).fetchall()
    options=[]
    for y,x,raw,source in rows:
        try:
            meta=json.loads(source);valid=datetime.fromisoformat(meta['forecastAt']);delta=abs((valid-at).total_seconds())
            if delta>1.6*3600:continue
            recorded=json.loads(raw)
            values={k:recorded[k] for k in PHYSICAL if k in recorded and not recorded.get(k+'Missing',1) and math.isfinite(recorded[k])}
            if not all(k in values for k in ('temperature','salinity','currentEast','currentNorth')):continue
            distance=math.hypot((y-lat)*111.2,(x-lon)*111.2*math.cos(math.radians(lat)))
            if distance>6:continue
            start=habitat.nearest_cell(lat,lon);donor=habitat.nearest_cell(y,x)
            if not start or not donor:continue
            water=habitat.water_distances(tuple(start[:2]),6).get(tuple(donor[:2]))
            if water is None:continue
            values.update(environmentEstimated=True,estimateDistanceKm=water,archivedConditions=True)
            options.append((delta+distance*60,values))
        except (KeyError,TypeError,ValueError):continue
    return min(options,key=lambda v:v[0])[1] if options else None
