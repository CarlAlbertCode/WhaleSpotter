"""Viewport forecasts with explicit geographic context and bounded regional caches.

The score transfers habitat evidence; it is not a calibrated whale probability.
No sailing radius, coordinate-only whale prior, or missing-data-as-zero label.
"""
import heapq
import math
from datetime import datetime, timedelta, timezone
from functools import lru_cache

_PREY = {}
_RESULTS = {}


def parse_bounds(query):
    raw = query.get('bounds', [''])[0]
    if not raw:
        return None
    try:
        bounds = tuple(round(float(v), 5) for v in raw.split(','))
        west, south, east, north = bounds
    except (ValueError, TypeError):
        raise ValueError('Invalid map bounds')
    if not all(math.isfinite(v) for v in bounds) or not (-180 <= west < east <= 180 and -85 <= south < north <= 85):
        raise ValueError('Invalid map bounds')
    return bounds


def coordinate(grid, cell):
    return grid['north']-(cell[0]+.5)*grid['dy'], grid['west']+(cell[1]+.5)*grid['dx']


def cell_key(grid, lat, lon):
    return math.floor((grid['north']-lat)/grid['dy']), math.floor((lon-grid['west'])/grid['dx'])


def terrain_embedding(values):
    return tuple(None if v is None or not math.isfinite(v) else math.log1p(max(0.,v))/scale if i<3 else v/scale
                 for i,(v,scale) in enumerate(zip(values,(.65,.9,1.1,.25))))


def terrain_similarity(a,b):
    deltas=[(x-y)**2 for x,y in zip(a,b) if x is not None and y is not None]
    return len(deltas)/4*math.exp(-sum(deltas)/len(deltas)) if deltas else 0.


def terrain_values(pack,cell,old=None):
    if old is not None:
        import habitat_transfer
        return habitat_transfer.terrain(old)
    if not pack.get('descriptorCompatible',False):
        return cell[2],None,None,None
    return cell[2],cell[4],cell[3],cell[5]


def water_distances(grid, wet, start, limit):
    """Distance in km over known water, without jumping land corners."""
    if start not in wet:
        return {}
    distances = {start: 0.}
    queue = [(0., *start)]
    while queue:
        distance, y, x = heapq.heappop(queue)
        if distance != distances[(y, x)]:
            continue
        latitude = grid['north']-(y+.5)*grid['dy']
        for dy, dx in ((1,0),(-1,0),(0,1),(0,-1),(1,1),(1,-1),(-1,1),(-1,-1)):
            key = y+dy, x+dx
            if key not in wet or (dy and dx and ((y,x+dx) not in wet or (y+dy,x) not in wet)):
                continue
            step = math.hypot(dy*grid['dy']*111.2, dx*grid['dx']*111.2*math.cos(math.radians(latitude)))
            value = distance+step
            if value <= limit and value < distances.get(key, math.inf):
                distances[key] = value
                heapq.heappush(queue, (value, *key))
    return distances


def _age(value, now):
    try:
        at = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if at.tzinfo is None:
            return math.inf
        return (now-at).total_seconds()/3600
    except (ValueError, TypeError, AttributeError):
        return math.inf


def observations(pack, reports, events, now, horizon, species):
    import run
    grid = pack['grid']; wet = {tuple(c[:2]) for c in pack['cells']}
    report_field, boat_field = {}, {}
    seen = set()
    for report in sorted(reports, key=lambda r: str(r.get('time', '')), reverse=True):
        age = _age(report.get('time'), now)
        kind = str(report.get('species', 'unknown')).lower()
        if not 0 <= age <= 48 or (species != 'both' and kind not in ('unknown','') and species not in kind):
            continue
        try:
            lat, lon = float(report['lat']), float(report['lon'])
        except (KeyError, ValueError, TypeError):
            continue
        if not math.isfinite(lat+lon) or run.in_tromso_exclusion(lat,lon):
            continue
        signature = (round(lat,2), round(lon,2), report['time'][:13])
        if signature in seen:
            continue
        seen.add(signature)
        elapsed = age+horizon; radius = min(40, 3+2*elapsed)
        for key, distance in water_distances(grid, wet, cell_key(grid,lat,lon), radius).items():
            support = 2**(-elapsed/10)*math.exp(-.5*(distance/max(1.5,radius/2))**2)
            if support > report_field.get(key,(0,None,None))[0]:
                report_field[key] = support, age, (lat,lon)
        if len(seen) >= 64:
            break
    latest = {}
    for event in events:
        if not event.get('encounterProxy') or event.get('mmsi') is None:
            continue
        age = _age(str(event.get('day'))+'T'+str(event.get('time'))+':00+00:00', now)
        try:
            lat, lon = float(event['lat']), float(event['lon'])
        except (KeyError,ValueError,TypeError):
            continue
        if not 0 <= age <= 6 or run.near_harbor(lat,lon) or run.in_tromso_exclusion(lat,lon):
            continue
        mmsi = event['mmsi']
        if mmsi not in latest or age < latest[mmsi][0]:
            latest[mmsi] = age, lat, lon
    for age, lat, lon in sorted(latest.values())[:80]:
        radius = min(30,6+2*horizon)
        for key,distance in water_distances(grid,wet,cell_key(grid,lat,lon),radius).items():
            value = 2**(-(age+horizon)/4)*math.exp(-.5*(distance/(radius/2.4))**2)
            boat_field.setdefault(key,[]).append((age,value,(lat,lon)))
    groups = {}
    for key,items in boat_field.items():
        best = (0.,0,None)
        for age,_,_ in items:
            group = sorted((i for i in items if abs(i[0]-age)<=1.5),key=lambda i:-i[1])
            value = min(1.,sum(v[1]*w for v,w in zip(group,(.45,.35,.2))))
            if value>best[0]:
                best = value,len(group),group[0][2]
        groups[key] = best
    return report_field, groups


def contains(polygon, lat, lon):
    inside = False
    if not polygon:
        return False
    py,px = polygon[-1]
    for y,x in polygon:
        if (y>lat) != (py>lat) and lon < (px-x)*(lat-y)/(py-y)+x:
            inside = not inside
        py,px = y,x
    return inside


def science(lat, lon, context):
    if not context:
        return 0.
    latest, carry, season = context
    support = 0.
    for p in latest.get('footprints',[]):
        distance = math.hypot((lat-p['lat'])*111.2,(lon-p['lon'])*111.2*math.cos(math.radians((lat+p['lat'])/2)))
        support = max(support,p['support']*math.exp(-.5*(distance/p['radiusKm'])**2)*carry)
    return min(1.,season*support)


def prey(pack, now, horizon, species, fields_at, progress, environment_revision=None):
    import habitat, herring, fishing_activity
    from array import array
    grid = pack['grid']; rows = pack['cells']
    context = habitat.science_context(now.date().isoformat(),species,now.date().isoformat())
    revisions = tuple((habitat.DATA/n).stat().st_mtime_ns if (habitat.DATA/n).exists() else 0
                      for n in ('herring_latest.json','gfw_latest.json','gfw_settings.json'))
    key = (pack['gridSignature'],pack.get('terrainSignature'),int(now.timestamp()//10800),species,revisions,environment_revision)
    if key not in _PREY:
        nodes,index = herring.make_graph(rows,lambda c:coordinate(grid,c),grid=grid)
        strengths,ages = {},{}
        for report,age in herring.active_records(now):
            code=report['area']; bucket=strengths.setdefault(code,{})
            identity=(report['vessel'],report['reportedAt'][:10])
            bucket[identity]=max(bucket.get(identity,0.),2**(-(age+12)/48))
            ages[code]=min(ages.get(code,math.inf),age)
        sources=[(herring.areas()[code],.65*(1-math.exp(-sum(v.values())/2)),ages[code]) for code,v in strengths.items()]
        effort=fishing_activity.support(now)
        seasons,catches,catch_ages=[],[],{}
        used=set()
        for i,n in enumerate(nodes):
            lat,lon=n['lat'],n['lon']; amount=0.
            for ai,(area,strength,age) in enumerate(sources):
                south,west,north,east=area['bounds']
                if south<=lat<=north and west<=lon<=east and contains(area['polygon'],lat,lon):
                    value=strength*(1+.12*effort.get((round(lat*100),round(lon*100)),0.))
                    amount+=value; catch_ages[i]=min(catch_ages.get(i,math.inf),age);used.add(ai)
            seasons.append(science(lat,lon,context)*n['area'])
            catches.append(min(1.,amount)*n['area'])
        states={0:[(array('f',seasons),array('f',catches)) for _ in range(3)]}
        if len(_PREY)>=2:_PREY.pop(next(iter(_PREY)))
        _PREY[key]={'nodes':nodes,'index':index,'states':states,'ages':catch_ages,'at':now,'used':len(used),
                    'peaks':[max((v/n['area'] for v,n in zip(trace,nodes)),default=0.) for trace in (seasons,catches)]}
    cache=_PREY[key];nodes=cache['nodes'];end=int(horizon)
    for hour in range(max(cache['states'])+1,end+1):
        progress('prey',hour-1,end)
        block=(hour-1)//3
        if cache.get('block')!=block:
            at=cache['at']+timedelta(hours=block*3+1.5)
            fields=fields_at(at)
            cache['rates']=[herring.transition_rates(nodes,fields,at,s) for s in range(3)]
            cache['plans']=[herring.transport_plan(r,3600) for r in cache['rates']]
            cache['block']=block
        cache['states'][hour]=[tuple(array('f',herring.transport(trace,cache['rates'][s],3600,cache['plans'][s])) for trace in pair)
                               for s,pair in enumerate(cache['states'][hour-1])]
    result={}
    for i,n in enumerate(nodes):
        values=[[min(cache['peaks'][t],pair[t][i]/n['area']) for pair in cache['states'][end]] for t in (0,1)]
        season=sum(values[0])/3; catch=sum(values[1])/3*2**(-horizon/48)
        spread=min(1.,max(max(v)-min(v) for v in values))
        for k in n['keys']:result[k]=(season,catch,spread,cache['ages'].get(i))
    summary=dict(herring.summary(now),localReports=cache['used'],outsideReportsUsed=0,
                 scope='view and buffered connected water',movementGridMetres=round(grid['dy']*111200*4),
                 boundary='No unobserved inflow is invented at the regional boundary')
    return result,summary


def _analogs(pack, fields, reports, events, now, species):
    import habitat, habitat_transfer as transfer, environment, environment_learning, run
    examples=[]; terrains=[]; used=set()
    candidates=[(r.get('lat'),r.get('lon'),r.get('time'),r.get('species','unknown'),True) for r in reports]
    candidates += [(e.get('lat'),e.get('lon'),str(e.get('day'))+'T'+str(e.get('time'))+':00+00:00','unknown',False)
                   for e in events if e.get('encounterProxy')]
    candidates.sort(key=lambda r:_age(r[2],now))
    bykey={tuple(c[:2]):c for c in pack['cells']}
    for lat,lon,stamp,kind,report in candidates:
        age=_age(stamp,now)
        if lat is None or lon is None or not 0<=age<=336:continue
        if species!='both' and str(kind).lower() not in ('unknown','') and species not in str(kind).lower():continue
        if not report and run.near_harbor(lat,lon):continue
        signature=(round(lat,2),round(lon,2),str(stamp)[:10])
        if signature in used:continue
        used.add(signature)
        c=bykey.get(cell_key(pack['grid'],lat,lon)); old=habitat.nearest_cell(lat,lon)
        values=terrain_values(pack,c,old) if c else transfer.terrain(old) if old else None
        if values is None:continue
        weight=2**(-age/72); terrains.append((terrain_embedding(values),weight))
        at=now-timedelta(hours=age)
        env=environment_learning.past_conditions(lat,lon,at,now)
        if not env and old:env=environment.water_fields(at,now).get(tuple(old[:2]))
        if env:examples.append((terrain_embedding(values),env,weight))
        if len(terrains)>=24:break
    if not terrains:
        terrains=[(terrain_embedding(p['terrain']),.5) for p in transfer.artifact().get('prototypes',[])[:24]]
    return terrains,examples


def transition(lat,lon,origin,env,horizon,match):
    if not horizon or origin is None:return 1.
    east=(lon-origin[1])*111.2*math.cos(math.radians(lat));north=(lat-origin[0])*111.2
    distance=math.hypot(east,north)
    u,v=env.get('currentEast'),env.get('currentNorth')
    along=(u*east+v*north)/distance if distance and u is not None and v is not None else 0.
    assistance=max(.85,min(1.15,1+.1*along))
    roughness=min(.12,(env.get('waveHeight') or 0)*.025)
    return max(.55,min(1.2,(.75+.45*match)*assistance*(1-roughness)))


def forecast(bounds, areas, events, now, horizon=0, species='both', progress=None):
    import norway_terrain, norway_environment, habitat, habitat_transfer as transfer, environment, environment_learning, wave_physics, run, fishing_activity
    progress=progress or (lambda *args:None)
    reports=run.read_sightings()
    revision=tuple((habitat.DATA/n).stat().st_mtime_ns if (habitat.DATA/n).exists() else 0 for n in
                   ('environment_latest.bin','wave_latest.bin','environment_model.json','habitat_transfer_model.json','herring_latest.json','gfw_latest.json','gfw_settings.json'))
    cachekey=(tuple(bounds),int(now.timestamp()//300),horizon,species,revision,repr(reports),
              tuple((e.get('mmsi'),e.get('day'),e.get('time'),e.get('lat'),e.get('lon')) for e in events if e.get('encounterProxy')))
    if cachekey in _RESULTS:return _RESULTS[cachekey]
    progress('terrain')
    pack=norway_terrain.terrain(bounds,spacing_m=400,now=now,progress=lambda *_:progress('terrain'))
    at=now+timedelta(hours=horizon)
    base={'grid':pack.get('grid'),'cells':[],'areas':[],'forecastAt':at.isoformat(),'generatedAt':now.isoformat(),
          'modelVersion':'0.13.0','probability':False,'confidence':'limited','searchUtility':True,'species':species,
          'coverage':{'mode':'viewport','requestedBounds':list(bounds),'terrainStatus':pack.get('status'),
                      'state':'unavailable','reason':pack.get('reason'),'zoomRequired':pack.get('status')=='zoom_required','travelLimit':False},
          'evidenceFields':['seabed','environment','season','past','boats','reports','seaState','herringCatches'],
          'evidenceColumns':[3,4,5,6,7,8,9,19]}
    if not pack.get('cells'):return base
    grid=pack['grid'];pack.setdefault('gridSignature',pack.get('signature'))
    progress('environment')
    physical=norway_environment.fields_for_pack(pack,at,now=now,progress=progress)
    fields=physical['cells'];status=physical['status']
    old_grid=habitat.grid(); old_keys=habitat.cells_by_key()
    old_fields=environment.water_fields(at,now); old_waves=wave_physics.fields_at(at,now)
    legacy_used=0;modeled_waves=0
    for c in pack['cells']:
        lat,lon=coordinate(grid,c);key=tuple(c[:2]);old_key=cell_key(old_grid,lat,lon)
        if old_key not in old_keys:continue
        env=old_fields.get(old_key)
        if env:fields[key]=dict(env);legacy_used+=1
        wave=wave_physics.at_cell(old_keys[old_key],old_waves,fields.get(key)) if fields.get(key) else None
        if wave:
            fields.setdefault(key,{}).update(wave)
            if not wave.get('waveEstimated'):modeled_waves+=1
    def fields_at(time):
        values=norway_environment.fields_for_pack(pack,time,now=now,progress=progress,include_waves=False)['cells']
        local=environment.water_fields(time,now)
        for c in pack['cells']:
            lat,lon=coordinate(grid,c); value=local.get(cell_key(old_grid,lat,lon))
            if value:values[tuple(c[:2])]=dict(value)
        return values
    progress('habitat')
    analogs,examples=_analogs(pack,fields,reports,events,now,species)
    artifact=transfer.artifact();model=artifact.get('model') if artifact.get('evaluation',{}).get('validated') and 0<=_age(artifact.get('generatedAt'),now)<=720 else None
    environmental_model=environment_learning.active_model(now)
    progress('prey')
    prey_values,prey_summary=prey(pack,now,horizon,species,fields_at,progress,(status.get('retrievedAt'),status.get('sourceSignature'),revision[:2]))
    report_field,boat_field=observations(pack,reports,events,now,horizon,species)
    rows=[]
    for i,c in enumerate(pack['cells']):
        if i%256==0:progress('cells',i,len(pack['cells']))
        lat,lon=coordinate(grid,c)
        if run.in_tromso_exclusion(lat,lon):continue
        key=tuple(c[:2]);env=fields.get(key) or {}
        old=old_keys.get(cell_key(old_grid,lat,lon))
        values=terrain_values(pack,c,old);embedded=terrain_embedding(values)
        match=max((terrain_similarity(embedded,v)*w for v,w in analogs),default=0.)
        environmental=max((math.sqrt(terrain_similarity(embedded,v)*(environment.similarity(env,e) or 0.))*w for v,e,w in examples),default=0.)
        season,catch,spread,catch_age=prey_values.get(key,(0.,0.,0.,None))
        boat,count,boat_origin=boat_field.get(key,(0.,0,None))
        report,report_age,origin=report_field.get(key,(0.,None,None))
        if run.near_harbor(lat,lon):boat=0.;count=0
        pattern=transfer.predict(model,values,at.month) if model and old is not None else 0.
        if environmental_model and old is not None and env:
            pattern=max(pattern,environment_learning.predictive_model.predict(environmental_model,environment_learning.features(old,env,at,now)))
        parts=[30*match,35*environmental*(.75 if env.get('environmentEstimated') else 1),
               10*season*(1-.4*spread),5*pattern,
               10*min(1.,boat*transition(lat,lon,boat_origin,env,horizon,match))*(.2+.8*match),
               45*min(1.,report*transition(lat,lon,origin,env,horizon,match)),0.,20*catch*(1-.4*spread)]
        parts[6]=-min(sum(parts),min(6.,max(0.,(env.get('waveHeight') or 0)-1)*1.5))
        total=sum(parts)
        if total>100:parts=[v*100/total for v in parts]
        wave=env.get('waveHeight') is not None;physical_used=env.get('temperature') is not None
        rows.append([c[0],c[1],round(max(0.,sum(parts)),1)]+[round(v,2) for v in parts[:7]]+
                    [count,report_age,1 if wave and env.get('waveEstimated') else 0 if wave else -1,
                     round(env['waveHeight'],2) if wave else None,round(env['wavePeriod'],1) if env.get('wavePeriod') is not None else None,
                     round(env['waveSpeed'],1) if env.get('waveSpeed') is not None else None,
                     1 if physical_used and env.get('environmentEstimated') else 0 if physical_used else -1,env.get('estimateDistanceKm'),
                     sum(env.get(k) is not None for k in environment.SIMILARITY_SCALES),round(parts[7],2),round(spread,3),catch_age,0.])
    progress('finishing')
    covered=sum(v.get('temperature') is not None for v in fields.values())
    source_times=[];sources=[]
    if status.get('retrievedAt') and covered>legacy_used:
        source_times.append(status['retrievedAt']);sources.append({'source':'regional NorKyst','retrievedAt':status['retrievedAt']})
    if legacy_used:
        stamp=environment.snapshot().get('retrievedAt')
        if stamp:source_times.append(stamp)
        sources.append({'source':'bundled-region NorKyst','retrievedAt':stamp,'cells':legacy_used})
    field_names=set(environment.SIMILARITY_SCALES)|set(status.get('fieldCoverage',{}))
    field_coverage={name:sum(v.get(name) is not None for v in fields.values()) for name in field_names}
    estimated_waves=sum(v.get('waveHeight') is not None and bool(v.get('waveEstimated')) for v in fields.values())
    stale_cells=sum(bool(v.get('environmentStale')) for v in fields.values())
    updated=min(source_times) if source_times else None
    environment_summary=dict(status,physicalAvailable=covered>0,timeAvailable=covered>0,
        state=('stale' if stale_cells else 'available') if covered else 'unavailable',physicalUpdated=updated,retrievedAt=updated,
        coveredSeaCells=covered,totalSeaCells=len(pack['cells']),sources=sources,
        fieldCoverage=field_coverage,missingFields=[name for name,count in field_coverage.items() if count<len(pack['cells'])],
        freshness='stale' if stale_cells else 'fresh' if covered else 'unavailable',staleSeaCells=stale_cells,
        waveEstimated=estimated_waves>0,waveCells=field_coverage.get('waveHeight',0),estimatedWaveCells=estimated_waves,
        waveMissingCells=len(pack['cells'])-field_coverage.get('waveHeight',0),
        waveSource=('MET WAM within its cached area; ' if modeled_waves else '')+'local wind-fetch estimates elsewhere when available',modeledWaveCells=modeled_waves)
    base.update(cells=rows,scoreCellMetres=round(grid['dy']*111200),environmentInputCount=len(environment.SIMILARITY_SCALES),
                environmentExamples=len(examples),habitatExamples='recent' if examples else 'historical',
                environmentModelValidated=False,transferValidated=False,localTransferValidated=bool(model),herringSummary=prey_summary,
                fishingSummary=fishing_activity.status(),environmentSummary=environment_summary,
                regional=True,weights={'habitatMax':30,'environmentMax':35,'seasonMax':10,'pastMax':5,'boatsMax':10,'reportsMax':45,'catchesMax':20})
    base['coverage'].update(state='available' if covered==len(pack['cells']) else 'limited',
                            bounds=pack.get('bounds'),gridSignature=pack['gridSignature'],
                            oceanFraction=round(covered/max(1,len(pack['cells'])),3),
                            regionalValidation=False,terrainSource=pack.get('source'))
    if len(_RESULTS)>=2:_RESULTS.pop(next(iter(_RESULTS)))
    _RESULTS[cachekey]=base
    return base
