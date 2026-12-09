import math
from datetime import datetime,timezone
import habitat

def boat_support(events,now,horizon):
    import run
    latest={}
    for e in events:
        if not e.get('encounterProxy'):continue
        age=(now-datetime.fromisoformat(e['day']+'T'+e['time']+':00+00:00')).total_seconds()/3600
        if not 0<=age<=6 or run.near_harbor(e['lat'],e['lon']) or run.in_tromso_exclusion(e['lat'],e['lon']):continue
        m=e.get('mmsi')
        if m is None:continue
        if m not in latest or age<latest[m][0]:latest[m]=(age,e)
    cells={}
    for m,(age,e) in sorted(latest.items(),key=lambda p:p[1][0])[:80]:
        c=habitat.nearest_cell(e['lat'],e['lon'])
        if not c:continue
        radius=min(30,6+2*horizon)
        for key,d in habitat.water_distances(tuple(c[:2]),radius).items():
            cells.setdefault(key,[]).append((age,2**(-(age+horizon)/4)*math.exp(-.5*(d/(radius/2.4))**2),(e['lat'],e['lon'])))
    result={}
    for key,items in cells.items():
        value=0;count=0;origin=None
        for age,_,_ in items:
            cluster=[(v,o) for a,v,o in items if abs(a-age)<=1.5]
            group=sorted((v for v,_ in cluster),reverse=True)
            score=min(1,sum(v*w for v,w in zip(group,(.45,.35,.20))))
            if score>value:value=score;count=len(group);origin=max(cluster,key=lambda p:p[0])[1]
        result[key]=(value,count,origin)
    return result

def report_support(reports,now,horizon,species):
    import run
    field={};used=set()
    for report in reports:
        try:
            age=(now-datetime.fromisoformat(report['time'].replace('Z','+00:00'))).total_seconds()/3600
            lat,lon=float(report['lat']),float(report['lon'])
        except (KeyError,ValueError,TypeError):continue
        kind=report.get('species','Unknown').lower()
        if species!='both' and kind not in ('unknown','') and species not in kind:continue
        if not 0<=age<=48 or run.near_harbor(lat,lon) or run.in_tromso_exclusion(lat,lon):continue
        c=habitat.nearest_cell(lat,lon)
        if not c:continue
        signature=(round(lat,2),round(lon,2),report['time'][:13])
        if signature in used:continue
        used.add(signature)
        elapsed=age+horizon;radius=min(40,3+2*elapsed);decay=2**(-elapsed/10)
        for key,d in habitat.water_distances(tuple(c[:2]),round(radius)).items():
            support=decay*math.exp(-.5*(d/max(1.5,radius/2))**2)
            if support>field.get(key,(0,None,None))[0]:field[key]=(support,age,(lat,lon))
    return field

def transition(lat,lon,origin,env,waves,horizon,habitat_match):
    """Bounded hypothetical habitat selection, not measured individual tracks."""
    if not horizon or not origin:return 1.
    east=(lon-origin[1])*38;north=(lat-origin[0])*111.2;length=math.hypot(east,north)
    current=0.
    if env and length>0:current=(env.get('currentEast',0)*east+env.get('currentNorth',0)*north)/length
    assistance=max(.85,min(1.15,1+.10*current))
    roughness=min(.12,(waves or {}).get('waveHeight',0)*.025)
    return max(.55,min(1.2,(.75+.45*habitat_match/100)*assistance*(1-roughness)))
