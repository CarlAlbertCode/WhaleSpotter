"""Bounded public environmental grids, stdlib-only on Android.

Physical forecasts, optical productivity and oxygen climatology remain distinct.
No missing field is treated as zero and no oxygen/plankton value is a fish sighting.
"""
import csv,gzip,io,json,math,re,threading,time
import grid_store
import urllib.error,urllib.parse,urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime,timezone,timedelta
from functools import lru_cache
from pathlib import Path
DATA=Path(__file__).resolve().parent/'data'
MET='https://thredds.met.no/thredds/dodsC/fou-hi/norkystv3_800m_m00_be'
PML='https://www.oceancolour.org/thredds/'
UA='WhaleSpotter/0.8 (https://github.com/CarlAlbertCode/WhaleSpotter)'
_LOCK=threading.Lock()
_THREAD=None


def parse_ascii(text):
    """DAP2 ASCII arrays: separate array headers from their bracketed row indices."""
    body=text.split('---------------------------------------------',1)[-1]
    output={};name=None
    for line in body.splitlines():
        line=line.strip()
        if not line:continue
        header=re.fullmatch(r'([A-Za-z_][\w.]*)((?:\[\d+\])+)',line)
        if header:
            name=header[1];output[name]={'shape':list(map(int,re.findall(r'\d+',header[2]))),'values':[]};continue
        if name is None:continue
        line=re.sub(r'^(?:\[\d+\])+\s*,?\s*','',line)
        try:output[name]['values'].extend(float(x.strip()) for x in line.split(',') if x.strip())
        except ValueError:raise ValueError('Unexpected environmental data format')
    for item in output.values():
        if len(item['values'])!=math.prod(item['shape']):raise ValueError('Incomplete environmental array')
    return output


def request_text(url,max_bytes=30000000):
    req=urllib.request.Request(url,headers={'User-Agent':UA,'Accept-Encoding':'gzip'})
    with urllib.request.urlopen(req,timeout=45) as response:
        raw=response.read(max_bytes+1)
        if len(raw)>max_bytes:raise ValueError('Environmental response exceeds bounded size')
        if response.headers.get('Content-Encoding')=='gzip':raw=gzip.decompress(raw)
    if len(raw)>80000000:raise ValueError('Expanded environmental response too large')
    return raw.decode('utf-8')


def ascii_query(base,query):
    return parse_ascii(request_text(base+'.ascii?'+urllib.parse.quote(query,safe=',.:')))


def read_json(path,default=None):
    try:return json.loads(path.read_text(encoding='utf-8'))
    except (OSError,ValueError):return default if default is not None else {}


def write_json(path,data):
    temp=path.with_suffix('.new');temp.write_text(json.dumps(data,separators=(',',':')),encoding='utf-8');temp.replace(path)


@lru_cache(maxsize=1)
def _grids():
    with gzip.open(DATA/'environment_grid.bin','rt') as f:return json.load(f)


def grid(spacing=None):
    bundle=_grids()
    spacing=spacing or snapshot().get('sampleSpacingM',1600)
    return bundle.get('native',bundle) if spacing==800 else bundle


@lru_cache(maxsize=2)
def _mapping(spacing):return {(r,c):(y,x) for r,c,y,x in grid(spacing)['mapping']}

def mapping():return _mapping(grid()['sampleSpacingM'])


@lru_cache(maxsize=1)
def _snapshot(mtime):
    try:
        return grid_store.read(DATA/'environment_latest.bin')
    except (OSError,ValueError):return {}


def snapshot():
    try:return _snapshot((DATA/'environment_latest.bin').stat().st_mtime_ns)
    except OSError:return {}


def packing(das,name):
    match=re.search(r'\b'+re.escape(name)+r'\s*\{(.*?)\n\s*\}',das,re.S)
    if not match:raise ValueError('Missing variable metadata: '+name)
    def value(key,default):
        m=re.search(r'\b'+key+r'\s+([^;]+);',match[1]);return float(m[1]) if m else default
    return value('scale_factor',1),value('add_offset',0),value('_FillValue',float('nan'))


def unpack(values,packing_info):
    scale,offset,fill=packing_info
    return [round(v*scale+offset,5) if math.isfinite(v) and v!=fill and abs(v)<1e20 else None for v in values]


def fetch_physical(now,domain=None,target='environment_latest.bin',history_hours=24,variables=None):
    dds=request_text(MET+'.dds',20000);das=request_text(MET+'.das',40000)
    if 'false_easting 3369600.0' not in das or 'standard_parallel 60.0' not in das:raise ValueError('Ocean model grid changed')
    count=int(re.search(r'Float64 time\[time = (\d+)\]',dds)[1])
    start=max(0,count-500)
    axes=ascii_query(MET,f'time[{start}:1:{count-1}],depth')
    if len(axes['depth']['values'])<10 or axes['depth']['values'][9]!=50:raise ValueError('Ocean depth levels changed')
    times=axes['time']['values'];near=min(range(len(times)),key=lambda i:abs(times[i]-now.timestamp()))
    first=max(0,near-history_hours);last=min(len(times)-1,near+24)
    indices=list(range(first,last+1,3))
    if not indices or abs(times[near]-now.timestamp())>6*3600:raise ValueError('Ocean forecast does not cover today')
    g=domain if domain is not None else grid(800);box=f"[{g['y0']}:{g['stride']}:{g['y1']}][{g['x0']}:{g['stride']}:{g['x1']}]"
    ts=f'[{start+indices[0]}:3:{start+indices[-1]}]';depth='[0:9:9]'
    fields={};n=g['width']*g['height'];slots=len(indices)
    for names,level in (variables or [(('temperature','salinity'),depth),(('u_eastward','v_northward'),depth),(('Uwind_eastward','Vwind_northward'),'')]):
        for name in names:
            data=ascii_query(MET,name+ts+level+box)
            item=data[name+'.'+name]
            expected=[slots,2,g['height'],g['width']] if level else [slots,g['height'],g['width']]
            if item['shape']!=expected:raise ValueError('Unexpected ocean subset shape')
            fields[name]=grid_store.Values(grid_store.compact(unpack(item['values'],packing(das,name))))
            del data,item
            time.sleep(1)
    selected=[datetime.fromtimestamp(times[i],timezone.utc).isoformat() for i in indices]
    result={'source':'MET Norway NorKyst v3','url':'https://norkyst.github.io/model_doc/index.html',
            'retrievedAt':now.isoformat(),'times':selected,'depthsM':[0,50],
            'nativeResolutionM':800,'sampleSpacingM':g['sampleSpacingM'],'timeSpacingHours':3,'fields':fields,
            'missingValue':None,'scope':'model forecasts/analyses, not direct observations'}
    temp=(DATA/target).with_suffix('.new')
    grid_store.write(temp,result)
    temp.replace(DATA/target)
    return {'status':'available','retrievedAt':now.isoformat(),'timeThrough':selected[-1],
            'surfaceCells':sum(v is not None for v in fields['temperature'][((near-first)//3)*2*n:((near-first)//3)*2*n+n])}


def fetch_chlorophyll(now):
    catalog=PML+f'catalog/cci/v6.0-1km-release/geographic/{now.year}/catalog.xml'
    root=ET.fromstring(request_text(catalog,1000000))
    candidates=[]
    for node in root.iter():
        path=node.attrib.get('urlPath','');m=re.search(r'-(20\d{6})-fv',path)
        if m:
            day=datetime.strptime(m[1],'%Y%m%d').replace(tzinfo=timezone.utc)
            if day<=now:candidates.append((day,path))
    if not candidates:raise ValueError('No published chlorophyll file')
    day,path=max(candidates)
    if (now-day).days>14:return {'status':'stale','date':day.isoformat(),'reason':'Latest optical file is older than 14 days'}
    base=PML+'dodsC/'+path
    dds=request_text(base+'.dds',30000);das=request_text(base+'.das',150000)
    dims={name:int(n) for name,n in re.findall(r'(?:Float32|Float64) (lat|lon)\[\w+ = (\d+)\]',dds)}
    axes=ascii_query(base,f"lat[0:{dims['lat']-1}:{dims['lat']-1}],lon[0:{dims['lon']-1}:{dims['lon']-1}]")
    bounds={}
    for axis,lo,hi in [('lat',68.5,71.2),('lon',15.5,24.5)]:
        a,b=axes[axis]['values'];step=(b-a)/(dims[axis]-1)
        ends=sorted([round((lo-a)/step),round((hi-a)/step)])
        bounds[axis]=(max(0,ends[0]),min(dims[axis]-1,ends[1]),a,step)
    y0,y1,lat0,dy=bounds['lat'];x0,x1,lon0,dx=bounds['lon']
    data=ascii_query(base,f'chlor_a[0][{y0}:4:{y1}][{x0}:4:{x1}]')
    item=data.get('chlor_a.chlor_a') or data.get('chlor_a')
    if not item:raise ValueError('Missing chlorophyll variable')
    values=unpack(item['values'],packing(das,'chlor_a'))
    points=[];width=(x1-x0)//4+1
    for i,value in enumerate(values):
        if value is not None and 0<value<100:
            y,x=divmod(i,width);points.append([round(lat0+(y0+4*y)*dy,5),round(lon0+(x0+4*x)*dx,5),round(value,4)])
    result={'source':'ESA OC-CCI / Plymouth Marine Laboratory','url':'https://www.oceancolour.org/faq',
            'date':day.isoformat(),'retrievedAt':now.isoformat(),'units':'mg/m3','points':points,
            'status':'available' if points else 'no valid pixels','scope':'optical plankton proxy; not herring biomass; clouds and darkness can remove coverage'}
    write_json(DATA/'chlorophyll_latest.json',result)
    return {k:v for k,v in result.items() if k!='points'}|{'validPixels':len(points)}


def fetch_oxygen(now):
    current=read_json(DATA/'oxygen_climatology.json')
    if current.get('month')==now.month:return {'status':'climatology','month':now.month,'resolutionDegrees':1}
    url=f'https://www.ncei.noaa.gov/data/oceans/woa/WOA23/DATA/oxygen/csv/all/1.00/woa23_all_o{now.month:02d}mn01.csv.gz'
    with urllib.request.urlopen(urllib.request.Request(url,headers={'User-Agent':UA}),timeout=45) as response:raw=response.read(8000000)
    lines=gzip.decompress(raw).decode().splitlines();depths=list(map(float,lines[1].split(':',1)[1].split(',')))
    cells=[]
    for row in csv.reader(lines[2:]):
        if len(row)<3:continue
        lat,lon=map(float,row[:2])
        if 68<=lat<=72 and 14<=lon<=26:cells.append({'lat':lat,'lon':lon,'oxygenUmolKg':{str(depths[i]):float(v) for i,v in enumerate(row[2:]) if v.strip()}})
    write_json(DATA/'oxygen_climatology.json',{'source':'NOAA WOA23 oxygen statistical mean, 1965-2022',
            'url':'https://www.ncei.noaa.gov/products/world-ocean-atlas','month':now.month,'resolutionDegrees':1,
            'currentObservation':False,'units':'micromole/kg','cells':cells})
    return {'status':'climatology','month':now.month,'resolutionDegrees':1}


def refresh(now=None):
    now=now or datetime.now(timezone.utc)
    if not _LOCK.acquire(blocking=False):return
    try:
        import wave_physics, herring, herring_environment, fishing_activity
        state=read_json(DATA/'environment_status.json')
        for name,fetch,ttl in [('herring',herring.fetch,3*3600),('physical',fetch_physical,3*3600),('herringPhysical',herring_environment.fetch,3*3600),('gfw',fishing_activity.fetch,24*3600),('waves',wave_physics.fetch,3*3600),('chlorophyll',fetch_chlorophyll,24*3600),('oxygen',fetch_oxygen,24*3600)]:
            prior=state.get(name,{})
            due=prior.get('nextAttempt',0)
            if name=='physical' and prior.get('status')=='available' and prior.get('retrievedAt'):
                due=min(due,datetime.fromisoformat(prior['retrievedAt']).timestamp()+ttl)
            if due>now.timestamp():continue
            try:result=fetch(now);result.setdefault('nextAttempt',now.timestamp()+ttl)
            except Exception as exc:
                retry=3600
                if isinstance(exc,urllib.error.HTTPError) and exc.code in (429,503):
                    try:retry=max(retry,int(exc.headers.get('Retry-After','3600')))
                    except ValueError:retry=6*3600
                result={'status':'unavailable','reason':str(exc)[:180],'nextAttempt':now.timestamp()+retry}
            state[name]=result;write_json(DATA/'environment_status.json',state)
    finally:_LOCK.release()


def start_refresh():
    global _THREAD
    if _THREAD is None or not _THREAD.is_alive():
        _THREAD=threading.Thread(target=refresh,daemon=True,name='environment-refresh');_THREAD.start()


def time_bracket(snap,at,now,ttl=48*3600):
    """Interpolate only adjacent published frames; never bridge a forecast gap."""
    import bisect
    if not snap.get('times') or not 0<=(now-datetime.fromisoformat(snap['retrievedAt'])).total_seconds()<=ttl:return None
    times=[datetime.fromisoformat(t).timestamp() for t in snap['times']]
    t=at.timestamp();right=bisect.bisect_left(times,t)
    if right<len(times) and times[right]==t:return right,right,0.
    if right==0 or right==len(times):
        nearest=0 if right==0 else len(times)-1
        return (nearest,nearest,0.) if abs(times[nearest]-t)<=1.6*3600 else None
    left=right-1;gap=times[right]-times[left]
    if gap<=0 or gap>3.1*3600:return None
    return left,right,round((t-times[left])/gap,4)


def frame(at,now=None):
    snap=snapshot();bracket=time_bracket(snap,at,now or datetime.now(timezone.utc))
    if bracket is None:return None
    a,b,w=bracket
    return snap,a if w<.5 else b


def blend(a,b,w):
    if w==0:return a
    if a is None or b is None:return None
    return a+(b-a)*w


class PhysicalFrame(list):
    def __init__(self,spacing):
        super().__init__();self.sample_spacing=spacing


@lru_cache(maxsize=1)
def _frame_values(mtime,slot,right=None,weight=0.):
    snap=_snapshot(mtime);g=grid(snap.get('sampleSpacingM',1600));n=g['width']*g['height'];fields=snap['fields'];out=PhysicalFrame(g['sampleSpacingM'])
    right=slot if right is None else right
    def val(name,i,deep=0):
        levels=1 if name.startswith(('Uwind','Vwind')) else 2
        return blend(fields[name][(slot*levels+deep)*n+i],fields[name][(right*levels+deep)*n+i],weight)
    times=snap['times']
    earlier_valid=slot>=1 and right>=1 and all(abs((datetime.fromisoformat(times[j])-datetime.fromisoformat(times[j-1])).total_seconds()-10800)<=60 for j in {slot,right})
    def earlier(name,i):
        if not earlier_valid:return None
        return blend(fields[name][((slot-1)*2)*n+i],fields[name][((right-1)*2)*n+i],weight)
    for i in range(n):
        t=val('temperature',i);sal=val('salinity',i);u=val('u_eastward',i);v=val('v_northward',i)
        if any(x is None for x in (t,sal,u,v)):out.append(None);continue
        t50=val('temperature',i,1);s50=val('salinity',i,1)
        u50=val('u_eastward',i,1);v50=val('v_northward',i,1)
        uw=val('Uwind_eastward',i);vw=val('Vwind_northward',i)
        out.append({'temperature':t,'salinity':sal,'currentEast':u,'currentNorth':v,'currentSpeed':math.hypot(u,v),
                    'currentEast50m':u50,'currentNorth50m':v50,'temperature50m':t50,'salinity50m':s50,'thermalStratification':t-t50 if t50 is not None else None,
                    'salinityStratification':s50-sal if s50 is not None else None,
                    'currentShear':math.hypot(u-u50,v-v50)/50 if u50 is not None and v50 is not None else None,
                    'windSpeed':math.hypot(uw,vw) if uw is not None and vw is not None else None,
                    'windDirection':math.degrees(math.atan2(uw,vw))%360 if uw is not None and vw is not None else None})
        old_t=earlier('temperature',i);old_s=earlier('salinity',i);old_u=earlier('u_eastward',i);old_v=earlier('v_northward',i)
        out[-1].update(temperatureChange3h=t-old_t if old_t is not None else None,
                       salinityChange3h=sal-old_s if old_s is not None else None,
                       currentChange3h=math.hypot(u-old_u,v-old_v) if old_u is not None and old_v is not None else None)

    spacing=g['sampleSpacingM'];width=g['width']
    for i,values in enumerate(out):
        if values is None:continue
        y,x=divmod(i,width)
        neighbors=[out[yy*width+xx] for yy,xx in ((y-1,x),(y+1,x),(y,x-1),(y,x+1)) if 0<=yy<g['height'] and 0<=xx<width]
        neighbors=[v for v in neighbors if v is not None]
        for name,front in [('temperature','temperatureFront'),('salinity','salinityFront')]:
            values[front]=max((abs(v[name]-values[name])/(spacing/1000) for v in neighbors),default=None)
        values.update(convergence=None,vorticity=None,strain=None)
        if 0<y<g['height']-1 and 0<x<width-1:
            west,east,lower,upper=(out[i-1],out[i+1],out[i-width],out[i+width])
            if all(v is not None for v in (west,east,lower,upper)):
                angle=math.radians(g['coordinates'][i][1]-70);co,si=math.cos(angle),math.sin(angle)
                dux=(east['currentEast']-west['currentEast'])/(2*spacing);duy=(upper['currentEast']-lower['currentEast'])/(2*spacing)
                dvx=(east['currentNorth']-west['currentNorth'])/(2*spacing);dvy=(upper['currentNorth']-lower['currentNorth'])/(2*spacing)
                due=co*dux+si*duy;dun=-si*dux+co*duy
                dve=co*dvx+si*dvy;dvn=-si*dvx+co*dvy
                values.update(convergence=-(due+dvn),vorticity=dve-dun,strain=math.hypot(due-dvn,dun+dve))
    return out


def fields_at(at,now=None):
    bracket=time_bracket(snapshot(),at,now or datetime.now(timezone.utc))
    if bracket is None:return None
    return _frame_values((DATA/'environment_latest.bin').stat().st_mtime_ns,*bracket)


def cell_values(row,col,values):
    if values is None:return None
    spacing=getattr(values,'sample_spacing',None);g=grid(spacing)
    location=_mapping(spacing or g['sampleSpacingM']).get((row,col))
    if location is None:return None
    y,x=location
    if not (0<=y<g['height'] and 0<=x<g['width']):return None
    return values[y*g['width']+x]


def summary(now=None,at=None):
    now=now or datetime.now(timezone.utc);snap=snapshot();fields=fields_at(at or now,now)
    covered=sum(cell_values(r,c,fields) is not None for r,c,_,_ in grid()['mapping']) if fields else 0
    chl=read_json(DATA/'chlorophyll_latest.json');oxygen=read_json(DATA/'oxygen_climatology.json')
    return {'physicalSource':'MET Norway NorKyst v3','physicalUpdated':snap.get('retrievedAt'),
            'timeThrough':snap.get('times',[None])[-1], 'physicalAvailable':fields is not None,
            'coveredSeaCells':covered,'totalSeaCells':len(grid()['mapping']),'sampleSpacingM':grid()['sampleSpacingM'],
            'forecastAt':(at or now).isoformat(),'physicalFields':['temperature','temperature at 50 m','salinity','currents','wind','temperature and salinity fronts','thermal and salinity stratification','convergence','current shear','vorticity','strain','three-hour changes'],
            'chlorophyll':{k:chl.get(k) for k in ('status','date','scope')},'chlorophyllPixels':len(chl.get('points',[])),
            'oxygen':{'type':'1965–2022 climatology','resolutionDegrees':1,'month':oxygen.get('month'),'live':False},
            'prey':{'liveHerringBiomass':False,'basis':'published surveys, dated Sildelaget reporting areas and experimental herring movement scenarios'},
            'status':read_json(DATA/'environment_status.json')}


if __name__=='__main__':
    refresh();print(json.dumps(summary(),indent=2))


SIMILARITY_SCALES={'temperature':1.5,'salinity':1.5,'currentEast':.3,'currentNorth':.3,
            'thermalStratification':1.,'salinityStratification':1.,'temperatureFront':.15,'salinityFront':.3,'convergence':.0001,'currentShear':.01,'vorticity':.0001,'strain':.0001,'temperatureChange3h':.7,'salinityChange3h':.7,'currentChange3h':.3,'windSpeed':8.,'waveHeight':1.5,'wavePeriod':3.,'waveSteepness':.03}


def similarity(a,b):
    deltas=[((a[k]-b[k])/scale)**2 for k,scale in SIMILARITY_SCALES.items() if a.get(k) is not None and b.get(k) is not None]
    return math.exp(-sum(min(16,d) for d in deltas)/(2*len(deltas))) if len(deltas)>=4 else None


def point(lat,lon,at,now=None):
    import habitat
    now=now or datetime.now(timezone.utc);c=habitat.nearest_cell(lat,lon)
    values=cell_values(c[0],c[1],fields_at(at,now)) if c else None
    oxygen=read_json(DATA/'oxygen_climatology.json');regional=None
    if oxygen.get('month')==at.month:
        for cell in oxygen.get('cells',[]):
            if abs(lat-cell['lat'])<=.5 and abs(lon-cell['lon'])<=.5:regional=cell;break
    chl=read_json(DATA/'chlorophyll_latest.json');plankton=None
    if chl.get('date') and 0<=(now-datetime.fromisoformat(chl['date'])).total_seconds()<=14*86400:
        nearby=[p for p in chl.get('points',[]) if abs(p[0]-lat)<.04 and abs(p[1]-lon)<.1]
        if nearby:plankton=min(nearby,key=lambda p:((p[0]-lat)*111.2)**2+((p[1]-lon)*38)**2)[2]
    selected=frame(at,now)
    valid=selected[0]['times'][selected[1]] if selected else None
    return {'lat':lat,'lon':lon,'forecastAt':at.isoformat(),'physicalValidAt':valid,'physical':values,
            'depthM':c[2] if c else None,'oxygenRegionalClimatology':regional,
            'oxygenWarning':'1 degree monthly historical mean, not current fjord oxygen',
            'chlorophyllMgM3':plankton,'chlorophyllDate':chl.get('date'),'livePreyBiomass':None}


def wind_at_cell(row,col,at,now=None):
    snap=snapshot();bracket=time_bracket(snap,at,now or datetime.now(timezone.utc));spacing=snap.get('sampleSpacingM',1600);location=_mapping(spacing).get((row,col))
    if bracket is None or location is None:return None
    a,b,w=bracket;g=grid(spacing);y,x=location;n=g['width']*g['height'];i=y*g['width']+x
    u=blend(snap['fields']['Uwind_eastward'][a*n+i],snap['fields']['Uwind_eastward'][b*n+i],w)
    v=blend(snap['fields']['Vwind_northward'][a*n+i],snap['fields']['Vwind_northward'][b*n+i],w)
    if u is None or v is None:return None
    return {'windSpeed':math.hypot(u,v),'windDirection':math.degrees(math.atan2(u,v))%360}


@lru_cache(maxsize=4)
def _water_donors(missing,spacing=None):
    """Nearest distinct forecast samples reached through water, capped at 12 km."""
    import habitat,heapq
    sea=habitat.cells_by_key();locations=_mapping(spacing) if spacing else mapping();g=habitat.grid();missing=set(missing);result={}
    for start in missing:
        found=[];seen_sources=set();dist={start:0.};queue=[(0.,*start)]
        while queue and len(found)<3:
            d,y,x=heapq.heappop(queue);key=(y,x)
            if d!=dist[key]:continue
            source=locations.get(key)
            if key not in missing and source is not None and source not in seen_sources:
                found.append((key,d));seen_sources.add(source)
            for a,b in ((1,0),(-1,0),(0,1),(0,-1),(1,1),(1,-1),(-1,1),(-1,-1)):
                k=(y+a,x+b)
                if k not in sea or (a and b and ((y,x+b) not in sea or (y+a,x) not in sea)):continue
                step=math.hypot(a*g['dy']*111.2,b*g['dx']*111.2*math.cos(math.radians(g['north']-(y+.5)*g['dy'])))
                nd=d+step
                if nd<=12 and nd<dist.get(k,float('inf')):
                    dist[k]=nd;heapq.heappush(queue,(nd,*k))
        result[start]=found
    return result


def interpolate(values,donors):
    samples=[(values[k],1/max(.45,d)**2) for k,d in donors if values.get(k)]
    if not samples:return None
    keys=set().union(*(v.keys() for v,_ in samples));out={}
    for key in keys-{'windDirection','currentSpeed','environmentEstimated','estimateDistanceKm'}:
        parts=[(v[key],w) for v,w in samples if v.get(key) is not None]
        out[key]=sum(v*w for v,w in parts)/sum(w for _,w in parts) if parts else None
    angles=[(v['windDirection'],v.get('windSpeed') or 0,w) for v,w in samples if v.get('windDirection') is not None]
    if angles:
        east=sum(math.sin(math.radians(a))*u*w for a,u,w in angles);north=sum(math.cos(math.radians(a))*u*w for a,u,w in angles)
        out['windDirection']=math.degrees(math.atan2(east,north))%360
        out['windSpeed']=math.hypot(east,north)/sum(w for _,_,w in angles)
    if out.get('currentEast') is not None and out.get('currentNorth') is not None:out['currentSpeed']=math.hypot(out['currentEast'],out['currentNorth'])
    out.update(environmentEstimated=True,estimateDistanceKm=round(min(d for _,d in donors),2))
    return out


@lru_cache(maxsize=1)
def _water_values(stamp,slot,right=None,weight=0.):
    import habitat
    fields=_frame_values(stamp,slot,right,weight)
    direct={(c[0],c[1]):cell_values(c[0],c[1],fields) for c in habitat.grid()['cells']}
    missing=tuple(k for k,v in direct.items() if v is None)
    filled=dict(direct)
    for key,donors in _water_donors(missing,getattr(fields,'sample_spacing',grid()['sampleSpacingM'])).items():filled[key]=interpolate(direct,donors)
    return filled


def water_fields(at,now=None):
    bracket=time_bracket(snapshot(),at,now or datetime.now(timezone.utc))
    if bracket is None:return {}
    return _water_values((DATA/'environment_latest.bin').stat().st_mtime_ns,*bracket)
