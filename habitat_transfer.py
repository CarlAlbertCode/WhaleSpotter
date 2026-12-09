"""Coordinate-free habitat transfer for the vessel encounter proxy, not whale presence."""
import bisect
import json
import math
from collections import Counter
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

DATA=Path(__file__).resolve().parent/'data'
FEATURE_BINS=((25,50,100,200,400,800),(20,60,150,300,600),(20,60,150,400),(0.35,0.6,0.8,0.95))


def terrain(c):
    return (c[2],c[5],c[4],c[6])


def bins(values):
    return tuple(bisect.bisect_right(edges,value) for edges,value in zip(FEATURE_BINS,values))


def embedding(values):
    return (math.log1p(values[0])/.65,math.log1p(values[1])/.9,math.log1p(values[2])/1.1,values[3]/.25)


def similarity_embedded(a,b):
    return math.exp(-((a[0]-b[0])**2+(a[1]-b[1])**2+(a[2]-b[2])**2+(a[3]-b[3])**2)/4)


def similarity(a,b):
    return similarity_embedded(embedding(a),embedding(b))


def fit(rows):
    counts=[[[0,0] for _ in range(len(edges)+1)] for edges in FEATURE_BINS]
    monthly=[[0,0] for _ in range(12)]
    total=[0,0]
    for when,_,values,y in rows:
        total[y]+=1;monthly[when.month-1][y]+=1
        for feature,index in zip(counts,bins(values)):feature[index][y]+=1
    return {'counts':counts,'total':total,'monthly':monthly}


def month_rate(model,month):
    neg,pos=model['total'];base=(pos+1)/(neg+pos+2)
    n,p=model['monthly'][month-1]
    return (p+10*base)/(n+p+10)


def predict(model,values,month):
    rate=month_rate(model,month);logit=math.log(rate/(1-rate))
    neg,pos=model['total']
    for feature,index in zip(model['counts'],bins(values)):
        n,p=feature[index];k=len(feature)
        logit+=.5*math.log(((p+5)/(pos+5*k))/((n+5)/(neg+5*k)))
    return 1/(1+math.exp(-max(-30,min(30,logit))))


def evaluate(rows):
    days=sorted({row[0].date() for row in rows})
    if len(days)<12:return {'validated':False,'reason':'Need at least 12 separate days.'}
    cutoff=days[int(len(days)*.75)]
    training=[r for r in rows if r[0].date()<cutoff]
    held=[r for r in rows if r[0].date()>=cutoff]
    def errors(train,test):
        if len(train)<80 or len(test)<30 or len({r[3] for r in train})<2 or len({r[3] for r in test})<2:return None
        model=fit(train)
        return [(predict(model,r[2],r[0].month)-r[3])**2 for r in test],[(month_rate(model,r[0].month)-r[3])**2 for r in test]
    time_result=errors(training,held)
    spatial=[];baseline=[];folds=0
    for fold in range(4):
        group=lambda r:(math.floor(r[1][0]/.2)*31+math.floor(r[1][1]/.6))%4
        result=errors([r for r in rows if group(r)!=fold],[r for r in rows if group(r)==fold])
        if result:spatial.extend(result[0]);baseline.extend(result[1]);folds+=1
    if time_result is None or folds<2:return {'validated':False,'reason':'Need temporal and spatial holdouts with both outcomes.'}
    avg=lambda xs:sum(xs)/len(xs)
    tb,tbase=map(avg,time_result);sb,sbase=avg(spatial),avg(baseline)
    return {'validated':tb+.002<tbase and sb+.002<sbase,'laterTimeBrier':round(tb,4),
            'laterTimeSeasonBaseline':round(tbase,4),'spatialBrier':round(sb,4),
            'spatialSeasonBaseline':round(sbase,4),'spatialFolds':folds,'testFrom':str(cutoff),
            'testExamples':len(held),'target':'stop/circle during a recorded vessel visit, not whale presence',
            'reason':'Requires improvement over a seasonal baseline in both later-time and held-out-region tests.'}


def train_and_save(samples,counts=None):
    import habitat,run
    rows=[];coverage=Counter();prototypes={}
    for when,features,label in samples:
        lat,lon=features['latitude'],features['longitude']
        c=habitat.nearest_cell(lat,lon)
        if c is None or len(c)<7:continue
        y,x=habitat.coordinate(c)
        if run.near_harbor(y,x) or run.in_tromso_exclusion(y,x):continue
        values=terrain(c);rows.append((when,(lat,lon),values,int(label)))
        key=(math.floor(lat/.045),math.floor(lon/.13));coverage[key]+=1
        if label:
            b=bins(values)
            if b not in prototypes:prototypes[b]=[values,0]
            prototypes[b][1]+=1
    evaluation=evaluate(rows) if rows else {'validated':False,'reason':'No eligible training visits.'}
    result={'generatedAt':datetime.now(timezone.utc).isoformat(),'evaluation':evaluation,
            'features':['depth_m','local_relief_m','slope_m_per_km','sea_fraction'],
            'coordinatesUsedAsFeatures':False,'examples':len(rows),'positives':sum(r[3] for r in rows),
            'dataThrough':max((r[0].isoformat() for r in rows),default=None),
            'model':fit(rows) if rows else None,
            'coverage':[[*key,count] for key,count in coverage.items()],
            'prototypes':[{'terrain':values,'visits':count} for values,count in sorted(prototypes.values(),key=lambda p:-p[1])[:32]],
            'limitations':['Vessel behavior is a biased proxy.','Terrain similarity is exploratory, not a tested whale probability.',
                           'Unvisited water is unknown, never a whale-absence label.','No species identity is available from AIS.']}
    target=DATA/'habitat_transfer_model.json';temp=target.with_suffix('.tmp')
    temp.write_text(json.dumps(result,separators=(',',':')),encoding='utf-8');temp.replace(target)
    return {k:v for k,v in result.items() if k not in ('model','coverage','prototypes')}


@lru_cache(maxsize=1)
def _artifact(mtime):
    try:return json.loads((DATA/'habitat_transfer_model.json').read_text(encoding='utf-8'))
    except (OSError,ValueError):return {}


def artifact():
    try:return _artifact((DATA/'habitat_transfer_model.json').stat().st_mtime_ns)
    except OSError:return {}
