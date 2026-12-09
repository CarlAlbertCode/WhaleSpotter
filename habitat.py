"""Portable, research-led search index. Weights are declared choices, not fitted probabilities."""
import gzip
import json
import math
import heapq
from array import array
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
import threading

DATA=Path(__file__).resolve().parent/'data'
_CACHE={}
_LOCK=threading.Lock()


def cached_forecast(areas,events,now,horizon,species,window='14',avoid=(),origin=None,progress=None):
    observed=tuple((e.get('mmsi'),e.get('day'),e.get('time'),e.get('lat'),e.get('lon')) for e in events if e.get('encounterProxy'))
    revisions=tuple((DATA/name).stat().st_mtime_ns if (DATA/name).exists() else 0 for name in ('environment_latest.bin','wave_latest.bin','environment_model.json','habitat_transfer_model.json','herring_latest.json','herring_environment.bin','gfw_latest.json','gfw_settings.json'))
    import run
    report_version=repr(run.read_sightings())
    reported=tuple((a.get('lat'),a.get('lon'),a.get('whaleReports')) for a in areas if a.get('whaleReports'))
    key=(int(now.timestamp()//300),horizon,species,window,tuple(avoid),origin,observed,revisions,reported,report_version)
    with _LOCK:
        if key not in _CACHE:
            result=build_forecast(areas,events,now,horizon,species,avoid,origin,progress=progress)
            if horizon==0 and species=='both' and str(window)=='14' and not avoid and origin is None:
                try:
                    with gzip.open(DATA/'heatmap_preview.new','wt',compresslevel=1) as f:json.dump(result,f,separators=(',',':'),allow_nan=False)
                    (DATA/'heatmap_preview.new').replace(DATA/'heatmap_preview.bin')
                except OSError:pass
            if len(_CACHE)>=2:_CACHE.pop(next(iter(_CACHE)))
            _CACHE[key]=result
        return _CACHE[key]


@lru_cache(maxsize=1)
def grid():
    with gzip.open(DATA/'ocean_grid.bin','rt',encoding='utf-8') as f:return json.load(f)


@lru_cache(maxsize=1)
def cells_by_key():
    return {(c[0],c[1]):c for c in grid()['cells']}


def nearest_cell(lat,lon):
    g=grid();y=math.floor((g['north']-lat)/g['dy']);x=math.floor((lon-g['west'])/g['dx'])
    best=None;distance=1.5
    for a in range(-3,4):
        for b in range(-3,4):
            c=cells_by_key().get((y+a,x+b))
            if c is None:continue
            cy,cx=coordinate(c)
            d=math.hypot((cy-lat)*111.2,(cx-lon)*111.2*math.cos(math.radians(lat)))
            if d<distance:distance=d;best=c
    return best


def coordinate(c):
    g=grid()
    return g['north']-(c[0]+.5)*g['dy'],g['west']+(c[1]+.5)*g['dx']


@lru_cache(maxsize=1)
def evidence():
    return json.loads((DATA/'habitat_evidence.json').read_text(encoding='utf-8'))


def available_sources(as_of):
    return [s for s in evidence()['spatialSources'] if s['published']<=as_of.date().isoformat()]


@lru_cache(maxsize=16)
def science_context(day,species,cutoff):
    at=datetime.fromisoformat(day)
    surveys=[s for s in available_sources(datetime.fromisoformat(cutoff)) if s['kind']=='acoustic survey']
    latest=max(surveys,key=lambda s:s['published']) if surveys else None
    if latest is None:return None
    age=max(0,(at.date()-datetime.fromisoformat(latest['observed']).date()).days)
    seasonal={'orca':(.95,.75,.35,.2,.15,.15,.15,.15,.25,.75,1,1),
              'humpback':(.9,.45,.2,.15,.15,.15,.15,.15,.2,.6,1,1)}
    names=('orca','humpback') if species=='both' else (species,)
    season=sum(seasonal[n][at.month-1] for n in names)/len(names)
    return latest,2**(-age/730),season


def science_value(lat,lon,context):
    if context is None:return 0.,None
    latest,carry,season=context
    prey=0.
    for p in latest['footprints']:
        d2=((lat-p['lat'])*111.2/p['radiusKm'])**2+((lon-p['lon'])*38/p['radiusKm'])**2
        prey=max(prey,p['support']*math.exp(-.5*d2)*carry)
    telemetry=max(math.exp(-.5*(((lat-y)*111.2/45)**2+((lon-x)*38/45)**2))
                  for y,x in ((69.8,19.0),(70.08,21.4)))
    return min(100,100*season*(.08+.77*prey+.15*telemetry)),latest['id']


def science_score(lat,lon,at,species='both',as_of=None):
    return science_value(lat,lon,science_context(at.date().isoformat(),species,(as_of or at).date().isoformat()))


@lru_cache(maxsize=64)
def terrain_affinity(embedded):
    import habitat_transfer as transfer
    return array('d',(transfer.similarity_embedded(v,embedded) for _,_,_,_,v in cell_features()))


@lru_cache(maxsize=1)
def eligible_cells():
    import run
    return [c for c in grid()['cells'] if not run.near_harbor(*coordinate(c))
            and not run.in_tromso_exclusion(*coordinate(c))]


@lru_cache(maxsize=10)
def water_distances(start,limit=330):
    """Distance over connected grid water; never cross a land corner."""
    cells=cells_by_key();g=grid();distances={start:0.0};queue=[(0.0,*start)]
    while queue:
        d,y,x=heapq.heappop(queue)
        if d!=distances[(y,x)]:continue
        for a,b in ((1,0),(-1,0),(0,1),(0,-1),(1,1),(1,-1),(-1,1),(-1,-1)):
            key=(y+a,x+b)
            if key not in cells:continue
            if a and b and ((y,x+b) not in cells or (y+a,x) not in cells):continue
            step=math.hypot(a*g['dy']*111.2,b*g['dx']*111.2*math.cos(math.radians(g['north']-(y+.5)*g['dy'])))
            new=d+step
            if new<=limit and new<distances.get(key,float('inf')):
                distances[key]=new;heapq.heappush(queue,(new,*key))
    return distances


@lru_cache(maxsize=1)
def cell_features():
    import habitat_transfer as transfer
    return [(c,*coordinate(c),transfer.terrain(c),transfer.embedding(transfer.terrain(c))) for c in eligible_cells()]


@lru_cache(maxsize=4)
def seasonal_cells(day,species,cutoff):
    context=science_context(day,species,cutoff)
    return array('d',(science_value(lat,lon,context)[0] for _,lat,lon,_,_ in cell_features())),context[0]['id'] if context else None


def parse_search_options(query):
    """Only explicit, bounded coordinates reach route calculations."""
    def point(raw):
        parts=raw.split(',')
        if len(parts)!=2:raise ValueError('Invalid search point')
        lat,lon=map(float,parts)
        if not math.isfinite(lat) or not math.isfinite(lon) or not (-85<=lat<=85 and -180<=lon<=180):raise ValueError('Invalid search point')
        return round(lat,4),round(lon,4)
    raw=query.get('avoid',[''])[0]
    if len(raw)>300:raise ValueError('Too many skipped areas')
    avoid=tuple(point(item) for item in raw.split('|') if item)
    if len(avoid)>6:raise ValueError('At most six skipped areas')
    origin=point(query['from'][0]) if query.get('from',[''])[0] else None
    return avoid,origin


def build_forecast(areas,events,now,horizon=0,species='both',avoid=(),origin=None,progress=None):
    progress=progress or (lambda *args:None)
    progress('habitat')
    import run
    import habitat_transfer as transfer
    import environment,environment_learning,wave_physics,movement_evidence,herring
    environmental_model=environment_learning.active_model(now)
    at=now+timedelta(hours=horizon)
    models=[a for a in areas if a.get('modelScore') is not None and not a.get('unscored')]
    artifact=transfer.artifact()
    generated=artifact.get('generatedAt')
    age_days=(now-datetime.fromisoformat(generated)).total_seconds()/86400 if generated else float('inf')
    model=artifact.get('model') if artifact.get('evaluation',{}).get('validated') and 0<=age_days<=30 else None
    coverage={(y,x):n for y,x,n in artifact.get('coverage',[])}
    recent={};analogs={}
    for e in events:
        when=datetime.fromisoformat(e['day']+'T'+e['time']+':00+00:00')
        age=(now-when).total_seconds()/3600
        if not e.get('encounterProxy') or not 0<=age<=14*24:continue
        c=nearest_cell(e['lat'],e['lon'])
        if c is None or run.near_harbor(e['lat'],e['lon']) or run.in_tromso_exclusion(e['lat'],e['lon']):continue
        key=(e.get('mmsi',e.get('vessel','unknown')),e['day'])
        if key not in recent or age<recent[key][2]:recent[key]=(e['lat'],e['lon'],age,c)
    vessel_days=len(recent)
    for i,report in enumerate(run.read_sightings()):
        try:
            age=(now-datetime.fromisoformat(report['time'].replace('Z','+00:00'))).total_seconds()/3600
            lat,lon=float(report['lat']),float(report['lon']);kind=report.get('species','Unknown').lower()
        except (ValueError,TypeError,KeyError):continue
        if species!='both' and kind not in ('unknown','') and species not in kind:continue
        c=nearest_cell(lat,lon)
        if c and 0<=age<=14*24 and not run.near_harbor(lat,lon) and not run.in_tromso_exclusion(lat,lon):
            recent[('optional report',round(lat,2),round(lon,2),report['time'][:13])]=(lat,lon,age,c)
    for y,x,age,c in recent.values():
        values=transfer.terrain(c);key=values;weight=2**(-age/72)
        if key not in analogs or weight>analogs[key][1]:analogs[key]=(values,weight)
    analogs=list(analogs.values())
    if not analogs:analogs=[(p['terrain'],.5) for p in artifact.get('prototypes',[])]
    analogs=sorted(analogs,key=lambda p:-p[1])[:32]
    recent=list(recent.values())
    progress('prey',0,max(1,horizon))
    prey=herring.forecast(now,horizon,species,progress=progress)
    progress('environment')
    environmental=environment.water_fields(at,now)
    wave_fields=wave_physics.fields_at(at,now)
    reports=movement_evidence.report_support(run.read_sightings(),now,horizon,species)
    boats=movement_evidence.boat_support(events,now,horizon)
    env_examples=[]
    for y,x,age,c in sorted(recent,key=lambda p:p[2])[:24]:
        past_at=(now-timedelta(hours=age)).replace(minute=0,second=0,microsecond=0)
        past=environment.water_fields(past_at,now)
        value=past.get((c[0],c[1]))
        if not value:value=environment_learning.past_conditions(y,x,now-timedelta(hours=age),now)
        if value:
            wave=wave_physics.at_cell(c,wave_physics.fields_at(past_at,now),value)
            value=dict(value,**(wave or {}))
        if value:env_examples.append((transfer.terrain(c),value,2**(-age/72)*(.75 if value.get('environmentEstimated') else 1)))
    env_scores={}
    terrain_analogs=[(transfer.embedding(v),w) for v,w in analogs]
    env_terrain=[transfer.embedding(v) for v,_,_ in env_examples]
    # Grid-water distance for each recent cluster: uncertainty expands with age;
    # this is a search envelope, never a whale track inferred from vessel heading.
    movement={};movement_age={}
    for y,x,age,c in sorted(recent,key=lambda p:p[2])[:16]:
        if age>24:continue
        radius=min(24,4+1.3*(age+horizon));fresh=2**(-(age+horizon)/8)
        for key,d in water_distances((c[0],c[1]),round(radius)).items():
            support=100*fresh*math.exp(-.5*(d/max(2,radius/2))**2)
            if support>movement.get(key,0):movement[key]=support;movement_age[key]=age
    skipped=set()
    for lat,lon in avoid:
        c=nearest_cell(lat,lon)
        if c:skipped.update(water_distances((c[0],c[1]),10))
    origin_cell=nearest_cell(*origin) if origin else None
    travel=water_distances((origin_cell[0],origin_cell[1])) if origin_cell else None
    progress('habitat')
    features=cell_features()
    affinities=[(terrain_affinity(v),w) for v,w in terrain_analogs]
    environment_affinities=[terrain_affinity(v) for v in env_terrain]
    science,source=seasonal_cells(at.date().isoformat(),species,now.date().isoformat())
    cells=[];ranked=[]
    for ci,(c,lat,lon,values,embedded) in enumerate(features):
        if ci%512==0:progress('cells',ci,len(features))
        key=(c[0],c[1])
        if key in skipped:continue
        research=science[ci]
        match=max((100*v[ci]*w for v,w in affinities),default=0)
        learned=100*transfer.predict(model,values,at.month) if model else 0
        terrain_similarities=(v[ci] for v in environment_affinities)
        terrain_match=match
        env=environmental.get(key)
        waves=wave_physics.at_cell(c,wave_fields,env or environment.wind_at_cell(c[0],c[1],at,now))
        if env:env=dict(env,**(waves or {}),**herring.features(prey.get(key)))
        environment_used=env is not None and bool(env_examples)
        environmental_match=0.
        if environment_used:
            env_key=tuple(env.get(k) for k in environment.SIMILARITY_SCALES)
            if env_key not in env_scores:
                env_scores[env_key]=tuple(environment.similarity(env,e) or 0 for _,e,_ in env_examples)
            environmental_match=max((100*math.sqrt(t*e)*w for t,e,(_,_,w) in zip(terrain_similarities,env_scores[env_key],env_examples)),default=0)
            match=.4*match+.6*environmental_match
        pattern=learned
        if environmental_model and env:
            pattern=max(pattern,100*environment_learning.predictive_model.predict(environmental_model,environment_learning.features(c,env,at,now)))
        for a in models:
            d2=((lat-a['lat'])*111.2)**2+((lon-a['lon'])*38)**2
            if d2<=64:pattern=max(pattern,a['modelScore']*math.exp(-d2/32))
        activity=movement.get(key,0)
        observed=sum(coverage.get((math.floor(lat/.045)+a,math.floor(lon/.13)+b),0)
                     for a,b in ((0,0),(-1,0),(1,0),(0,-1),(0,1)))
        habitat_points=.30*terrain_match
        environment_points=.35*environmental_match*(.75 if env and env.get('environmentEstimated') else 1)
        prey_season,prey_catch,prey_spread,prey_age,prey_incoming=prey.get(key,(research/100,0,0,None,0))
        season_points=10*prey_season*(1-.4*prey_spread)
        catch_points=20*prey_catch*(1-.4*prey_spread)
        past_points=.05*pattern
        boat_value,boat_count,boat_origin=boats.get(key,(0,0,None))
        boat_points=10*min(1,boat_value*movement_evidence.transition(lat,lon,boat_origin,env,waves,horizon,match))*(.2+.8*match/100)
        report_value,report_age,report_origin=reports.get(key,(0,None,None))
        report_points=45*min(1,report_value*movement_evidence.transition(lat,lon,report_origin,env,waves,horizon,match))
        weather_penalty=min(6,max(0,(waves or {}).get('waveHeight',0)-1)*1.5)
        weather_penalty=min(weather_penalty,habitat_points+environment_points+season_points+past_points+boat_points+report_points+catch_points)
        contributions=[habitat_points,environment_points,season_points,past_points,boat_points,report_points,-weather_penalty,catch_points]
        total=sum(contributions)
        if total>100:contributions=[v*100/total for v in contributions]
        score=round(max(0,min(100,sum(contributions))),1)
        minutes=travel.get(key,0)/46.3*60 if travel is not None else None
        cells.append([c[0],c[1],score]+[round(v,2) for v in contributions[:7]]+[boat_count,report_age,
                     1 if (waves or {}).get('waveEstimated') else 0 if waves else -1,
                     round(waves['waveHeight'],2) if waves else None,
                     round(waves['wavePeriod'],1) if waves else None,
                     round(waves['waveSpeed'],1) if waves else None,
                     1 if env and env.get('environmentEstimated') else 0 if env else -1,
                     env.get('estimateDistanceKm') if env else None,
                     sum(env.get(k) is not None for k in environment.SIMILARITY_SCALES) if env else 0,
                     round(contributions[7],2),round(prey_spread,3),round(prey_age,1) if prey_age is not None else None,round(contributions[7]*prey_incoming/prey_catch,2) if prey_catch else 0.])
        ranked.append((score,activity,match,pattern,research,observed,lat,lon,c,source,minutes,environment_used,env))
    progress('smoothing')
    original={(p[0],p[1]):p for p in cells}
    for p in cells:
        y,x=p[:2];near=[original[k] for k in ((y-1,x),(y+1,x),(y,x-1),(y,x+1)) if k in original]
        if near:
            parts=[round((4*p[j]+sum(q[j] for q in near))/(4+len(near)),2) for j in [3,4,5,6,7,8,9,19,22]]
            p.append(parts)
        else:p.append(p[3:10]+[p[19],p[22]])
    for p in cells:
        parts=p.pop();p[3:10]=parts[:7];p[19]=parts[7];p[22]=min(p[19],parts[8]);p[2]=round(max(0,min(100,sum(parts[:8]))),1)
    progress('finishing')
    spots=[]
    for score,activity,match,pattern,research,observed,lat,lon,c,source,minutes,environment_used,env in sorted(ranked,key=lambda r:(r[0],r[6],r[7]),reverse=True):
        if any(run.haversine((lat,lon),(s['lat'],s['lon']))<14 for s in spots):continue
        reason='recent activity' if activity>=25 else 'similar habitat' if match>=25 else 'seasonal background'
        spots.append({'lat':round(lat,5),'lon':round(lon,5),'score':round(score),'kind':'research habitat',
                      'level':'high' if score>=65 else 'medium' if score>=35 else 'low',
                      'researchScore':round(research),'patternScore':round(pattern),'activityScore':round(activity),
                      'environmentUsed':environment_used,'environment':env,'habitatMatch':round(match),'recordedVisits':observed,'unexplored':observed==0,
                      'latestEvidenceHours':round(movement_age.get((c[0],c[1]),0),1) if (c[0],c[1]) in movement_age else None,
                      'reason':reason,'travelFromMinutes':round(minutes) if minutes is not None else None,
                      'travelHours':round(c[3]/46.3,2),'depthM':c[2],'sourceId':source,'ageHours':None,
                      'modelGeneratedAt':now.isoformat(),'confidenceLabel':'limited',
                      'encounterProxyVessels':0,'reviewedTourVessels':0,'inferredTourVessels':0,
                      'fishingVessels':0,'herringReports':0,'whaleReports':0})
        if len(spots)>=12:break
    g=grid()
    return {'grid':{k:g[k] for k in ('north','west','dy','dx','height','width')},'cells':cells,
            'areas':spots,'forecastAt':at.isoformat(),'speedKnots':25,'maxHours':3.5,
            'weights':{'seasonalSurvey':.10,'habitatMatch':.30,'environmentMatch':.35,'recentMovement':.10,'movementModel':.05,'reportsMax':45,'herringCatchesMax':20},
            'modelVersion':'0.12.0','generatedAt':now.isoformat(),'scoreCellMetres':round(g['dy']*111200),'environmentInputCount':len(environment.SIMILARITY_SCALES),
            'temporalInterpolation':True,
            'evidenceFields':['seabed','environment','season','past','boats','reports','seaState','herringCatches'],
            'evidenceColumns':[3,4,5,6,7,8,9,19],'herringSummary':herring.summary(now),'fishingSummary':__import__('fishing_activity').status(),
            'waveSource':'MET MyWaveWAM800 with currents; local wind-fetch estimate where missing',
            'probability':False,'species':species,'confidence':'limited','searchUtility':True,
            'recentVesselDays':vessel_days,'habitatExamples':'recent' if recent else 'historical' if analogs else 'none',
            'environmentSummary':environment.summary(now,at),'environmentExamples':len(env_examples),
            'environmentModelValidated':environmental_model is not None,
            'transferValidated':model is not None,'transferEvaluation':artifact.get('evaluation',{}),
            'skippedAreas':len(avoid),'skippedCells':len(skipped),'originSnapped':origin_cell is not None,
            'latestSurvey':max((s['published'] for s in available_sources(now)),default=None)}


def hindcast():
    """Freeze publication availability before the named 2026 observations.

    These user-nominated locations are evaluation queries only, never fit targets.
    """
    at=datetime(2026,11,5,tzinfo=timezone.utc)
    cutoff=datetime(2025,11,5,tzinfo=timezone.utc)
    scores=[science_score(*coordinate(c),at,as_of=cutoff)[0] for c in eligible_cells()]
    sites=[]
    for name,lat,lon in [('Spildra east',70.03,21.65),('Jøkelfjorden',70.07,21.85),('Burfjorden',69.95,22.05)]:
        c=nearest_cell(lat,lon)
        if c is None:sites.append({'name':name,'inRange':False});continue
        lat,lon=coordinate(c);value,_=science_score(lat,lon,at,as_of=cutoff)
        sites.append({'name':name,'lat':lat,'lon':lon,'travelHours':round(c[3]/46.3,2),
                      'priorIndex':round(value,1),'percentile':round(100*sum(s<=value for s in scores)/len(scores),1)})
    return {'publicationCutoff':cutoff.isoformat(),'forecastSeason':'November 2026',
            'sources':[s['id'] for s in available_sources(cutoff)],'sites':sites,
            'independentWhaleValidation':False,'retrospectiveRuleDesign':True,
            'finding':'Earlier research supports broad winter habitat. These site queries do not validate exact whale predictions; no independent dated whale positions were supplied. The 2025 December survey is excluded.'}
