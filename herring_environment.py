"""Coarse outer-domain ocean forcing, separate from saved native tour forecasts."""
import gzip,json
from functools import lru_cache
from pathlib import Path
import environment,grid_store
DATA=Path(__file__).resolve().parent/'data'

@lru_cache(maxsize=1)
def grid():
    with gzip.open(DATA/'herring_environment_grid.bin','rt') as f:return json.load(f)

@lru_cache(maxsize=1)
def mapping():return {(y,x):(a,b) for y,x,a,b in grid()['mapping']}

@lru_cache(maxsize=1)
def _snapshot(stamp):
    try:return grid_store.read(DATA/'herring_environment.bin')
    except (OSError,ValueError):return {}

def snapshot():
    try:return _snapshot((DATA/'herring_environment.bin').stat().st_mtime_ns)
    except OSError:return {}

def fetch(now):
    return environment.fetch_physical(now,domain=grid(),target='herring_environment.bin',history_hours=3,
        variables=[(('temperature','u_eastward','v_northward'),'[0:9:9]')])

def fields(at,now):
    snap=snapshot();bracket=environment.time_bracket(snap,at,now)
    if bracket is None:return {}
    g=grid();a,b,w=bracket;n=g['width']*g['height'];source=snap['fields'];samples={};out={}
    if snap.get('sampleSpacingM')!=g['sampleSpacingM']:return {}
    for key,(y,x) in mapping().items():
        index=y*g['width']+x
        if index not in samples:
            row={}
            for name,field in [('temperature','temperature'),('currentEast','u_eastward'),('currentNorth','v_northward')]:
                for level,suffix in [(0,''),(1,'50m')]:
                    values=source.get(field,[])
                    try:value=environment.blend(values[a*2*n+level*n+index],values[b*2*n+level*n+index],w)
                    except IndexError:value=None
                    row[name+suffix]=value
            samples[index]=dict(row,environmentEstimated=True,sourceSpacingM=g['sampleSpacingM']) if any(v is not None for v in row.values()) else None
        if samples[index] is not None:out[key]=samples[index]
    return out
