"""MET WAM sea-state fields and linear-wave diagnostics; never whale velocities."""
import gzip,json,math,re,base64,zlib
from array import array
from datetime import datetime,timezone
from functools import lru_cache
from pathlib import Path
import environment,grid_store
DATA=Path(__file__).resolve().parent/'data'
@lru_cache(maxsize=1)
def grid():
    with gzip.open(DATA/'wave_grid.bin','rt') as f:return json.load(f)
@lru_cache(maxsize=1)
def mapping():return {(r,c):i for r,c,i in grid()['mapping']}

def physics(height,period,depth):
    if any(v is None or not math.isfinite(v) for v in (height,period,depth)) or not (0<=height<30 and .5<period<40 and depth>0):return {}
    omega=2*math.pi/period
    k=dispersion(round(period,3),round(depth,1));kd=k*depth;c=omega/k
    group=.5*c*(1+(2*kd/math.sinh(2*kd) if kd<100 else 0))
    return {'waveHeight':height,'wavePeriod':period,'waveSpeed':c,'waveGroupSpeed':group,
            'waveSteepness':height*k/(2*math.pi),'waveEnergyFlux':1025*9.81*height**2/16*group}

@lru_cache(maxsize=65536)
def dispersion(period,depth):
    omega=2*math.pi/period;depth=max(.1,depth)
    k=max(omega**2/9.81,omega/math.sqrt(9.81*depth))
    for _ in range(8):
        t=math.tanh(k*depth)
        k=max(1e-9,k-(9.81*k*t-omega**2)/(9.81*(t+k*depth*(1-t*t))))
    return k


def fetch(now):
    g=grid();u=g['url'];dds=environment.request_text(u+'.dds');das=environment.request_text(u+'.das')
    count=int(re.search(r'Float64 time\[time = (\d+)\]',dds)[1]);start=max(0,count-200)
    times=environment.ascii_query(u,f'time[{start}:1:{count-1}]')['time']['values']
    near=min(range(len(times)),key=lambda i:abs(times[i]-now.timestamp()))
    if abs(times[near]-now.timestamp())>3*3600:raise ValueError('Wave forecast does not cover today')
    first=max(0,near-24);last=min(len(times)-1,near+27);indices=list(range(first,last+1,3))
    box=f"[{start+indices[0]}:3:{start+indices[-1]}][{g['y0']}:1:{g['y1']}][{g['x0']}:1:{g['x1']}]"
    fields={}
    for name in ('hs','tp','thq'):
        item=environment.ascii_query(u,name+box)[name+'.'+name]
        if item['shape']!=[len(indices),g['height'],g['width']]:raise ValueError('Wave grid changed')
        fields[name]=environment.unpack(item['values'],environment.packing(das,name))
    data={'source':'MET MyWaveWAM800 NordNorge with currents','retrievedAt':now.isoformat(),
          'times':[datetime.fromtimestamp(times[i],timezone.utc).isoformat() for i in indices],
          'nativeResolutionM':800,'fields':fields,'directionConvention':'towards, degrees clockwise from north'}
    grid_store.write(DATA/'wave_latest.new',data)
    (DATA/'wave_latest.new').replace(DATA/'wave_latest.bin')
    return {'status':'available','retrievedAt':now.isoformat(),'timeThrough':data['times'][-1]}

@lru_cache(maxsize=1)
def _snapshot(stamp):
    return grid_store.read(DATA/'wave_latest.bin')

def snapshot():
    try:return _snapshot((DATA/'wave_latest.bin').stat().st_mtime_ns)
    except (OSError,ValueError):return {}

@lru_cache(maxsize=1)
def _values(stamp,slot,right=None,weight=0.):
    s=_snapshot(stamp);g=grid();n=g['width']*g['height'];out=[]
    right=slot if right is None else right
    for i,depth in enumerate(g['depth']):
        h=environment.blend(s['fields']['hs'][slot*n+i],s['fields']['hs'][right*n+i],weight)
        t=environment.blend(s['fields']['tp'][slot*n+i],s['fields']['tp'][right*n+i],weight)
        v=physics(h,t,depth)
        if v:
            a=s['fields']['thq'][slot*n+i];b=s['fields']['thq'][right*n+i]
            v['waveDirection']=(a+((b-a+180)%360-180)*weight)%360 if a is not None and b is not None else a if not weight else None
        out.append(v or None)
    return out

def fields_at(at,now=None):
    now=now or datetime.now(timezone.utc);s=snapshot()
    bracket=environment.time_bracket(s,at,now,24*3600)
    if bracket is None:return None
    return _values((DATA/'wave_latest.bin').stat().st_mtime_ns,*bracket)

def cell_values(row,col,values):
    i=mapping().get((row,col));return values[i] if i is not None and values is not None else None

@lru_cache(maxsize=1)
def sea_mask():
    import habitat
    return base64.b64decode(habitat.grid().get('seaMask',''))

def fetch_grid_signature(g):
    return [g[k] for k in ('north','west','dy','dx','height','width')]+[zlib.crc32(g.get('seaMask','').encode())]


@lru_cache(maxsize=1)
def _fetch_table(grid_id):
    import habitat
    g=habitat.grid()
    try:
        with gzip.open(DATA/'wind_fetch.bin','rb') as f:
            header=json.loads(f.readline());values=f.read()
        if header['grid']!=fetch_grid_signature(g) or len(values)!=len(g['cells'])*16:return None
        indices=array('i',[-1])*(g['height']*g['width'])
        for i,c in enumerate(g['cells']):indices[c[0]*g['width']+c[1]]=i*16
        return indices,values
    except (OSError,ValueError,KeyError,EOFError):return None


@lru_cache(maxsize=65536)
def wind_fetch(row,col,sector):
    import habitat
    g=habitat.grid();table=_fetch_table(id(g))
    if table and 0<=row<g['height'] and 0<=col<g['width']:
        offset=table[0][row*g['width']+col]
        if offset>=0:
            step=table[1][offset+sector%16]
            return max(.225,(step-.5)*.45)*1000 if step else 45000.
    return wind_fetch_trace(row,col,sector)


def wind_fetch_trace(row,col,sector):
    """Upwind open-water fetch; land stops wave growth. Sector is 22.5 degrees."""
    import habitat
    g=habitat.grid();cells=habitat.cells_by_key();mask=sea_mask();angle=math.radians(sector*22.5)
    # Wind vector points TO: trace backwards to the windward shoreline.
    for step in range(1,101):
        distance=step*.45
        y=round(row+math.cos(angle)*distance/(g['dy']*111.2))
        x=round(col-math.sin(angle)*distance/(g['dx']*38))
        if not (0<=y<g['height'] and 0<=x<g['width']):return 45000.
        bit=y*g['width']+x
        wet=bool(mask[bit//8] & (1<<(7-bit%8))) if mask else (y,x) in cells
        if not wet:return max(.225,(step-.5)*.45)*1000
    return 45000.

def estimated(row,col,env,depth):
    if not env or env.get('windSpeed') is None or env.get('windDirection') is None:return None
    u=max(.1,env['windSpeed']);fetch=wind_fetch(row,col,round(env['windDirection']/22.5)%16)
    nondim=9.81*fetch/(u*u)
    dh=max(1e-6,math.tanh(.530*(9.81*depth/(u*u))**.75))
    dt=max(1e-6,math.tanh(.833*(9.81*depth/(u*u))**.375))
    hs=.283*u*u/9.81*dh*math.tanh(.0125*nondim**.42/dh)
    period=max(.6,7.54*u/9.81*dt*math.tanh(.077*nondim**.25/dt))
    result=physics(min(hs,.6*depth),period,depth)
    result.update(waveEstimated=True,waveDirection=env['windDirection'],fetchM=fetch)
    return result

def at_cell(c,values,env):
    result=cell_values(c[0],c[1],values)
    return dict(result,waveEstimated=False) if result else estimated(c[0],c[1],env,c[2])
