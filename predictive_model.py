"""Portable models for future vessel encounter-proxy outcomes.

No model is published until a time-separated test beats a simple baseline.
The target is vessel stop/circle behavior during a later visit, not whale presence.
"""
import json
import math

FEATURES = (
    'latitude', 'longitude', 'season_sin', 'season_cos',
    'hour_sin', 'hour_cos', 'wave_height_m', 'current_speed_ms',
    'current_east_ms', 'current_north_ms', 'water_temp_c',
    'model_distance_km', 'fishing_boats_6h',
    'tour_encounter_proxies_24h', 'tour_encounter_proxies_7d',
    'tour_encounter_proxies_14d', 'tour_search_days_14d',
    'hours_since_tour_encounter', 'whale_reports_24h', 'herring_reports_24h'
)
ENVIRONMENT = {'wave_height_m', 'current_speed_ms', 'current_east_ms',
               'current_north_ms', 'water_temp_c'}


def sigmoid(value):
    if value >= 0:
        z = math.exp(-min(value, 700))
        return 1 / (1 + z)
    z = math.exp(max(value, -700))
    return z / (1 + z)


def _fit(rows, names):
    xs = [[float(features[name]) for name in names] for features, _ in rows]
    ys = [label for _, label in rows]
    means = [sum(x[j] for x in xs)/len(xs) for j in range(len(names))]
    scales = [max(1e-6, (sum((x[j]-means[j])**2 for x in xs)/len(xs))**.5)
              for j in range(len(names))]
    zs = [[max(-5, min(5, (x[j]-means[j])/scales[j]))
           for j in range(len(names))] for x in xs]
    rate = (sum(ys)+.5)/(len(ys)+1)
    bias = math.log(rate/(1-rate))
    weights = [0.0]*len(names)
    for _ in range(800):
        errors = [sigmoid(bias+sum(w*z for w,z in zip(weights,x)))-y
                  for x,y in zip(zs,ys)]
        bias -= .08*sum(errors)/len(errors)
        for j in range(len(names)):
            gradient = sum(error*x[j] for error,x in zip(errors,zs))/len(errors)
            weights[j] -= .08*(gradient+.03*weights[j])
    return {'names': list(names), 'means': means, 'scales': scales,
            'weights': weights, 'bias': bias}


def predict(model, features):
    if model.get('kind')=='boosted_trees':return boosted_predict(model,features)
    if model.get('kind')=='ensemble':return sum(predict(part,features) for part in model['models'])/len(model['models'])
    value = model['bias']
    for name,mean,scale,weight in zip(model['names'],model['means'],
                                       model['scales'],model['weights']):
        value += weight*max(-5,min(5,(float(features[name])-mean)/scale))
    return sigmoid(value)


def _brier(predictions, labels):
    return sum((p-y)**2 for p,y in zip(predictions,labels))/len(labels)


def readiness(rows, include_model=False):
    usable = []
    pending = censored = 0
    for issued,area,features_json,target in rows:
        if target is None:
            pending += 1
        elif target == -1:
            censored += 1
        elif target in (0,1):
            try:
                features = json.loads(features_json)
                if all(math.isfinite(float(features[name])) for name in FEATURES):
                    usable.append((issued,area,features,target))
            except (ValueError,TypeError,KeyError):
                pass
    positive = sum(target for *_,target in usable)
    negative = len(usable)-positive
    days = sorted({issued[:10] for issued,*_ in usable})
    result = {'target':'vessel stop/circle within 6 hours of a later visit',
              'whalePresenceProbability':False, 'usable':len(usable),
              'positive':positive,'negative':negative,'pending':pending,
              'noSearchEffort':censored,'days':len(days),'validated':False}
    areas = sorted({area for _,area,_,_ in usable})
    if len(usable)<150 or positive<40 or negative<40 or len(days)<20 or len(areas)<3:
        result['reason']='Need 150 visited-area outcomes, 40 of each kind, 20 days, and three areas.'
        return result
    cut = days[max(1,int(len(days)*.75))]
    train = [(f,y) for issued,_,f,y in usable if issued[:10]<cut]
    test = [(f,y) for issued,_,f,y in usable if issued[:10]>=cut]
    test_positives=sum(y for _,y in test)
    if len(train)<90 or len(test)<30 or not 10<=test_positives<=len(test)-10:
        result['reason']='Need more time-separated test visits with both outcomes.'
        return result
    full = _fit(train,FEATURES)
    no_env = _fit(train,tuple(name for name in FEATURES if name not in ENVIRONMENT))
    labels = [y for _,y in test]
    scores = [predict(full,f) for f,_ in test]
    env_free_scores = [predict(no_env,f) for f,_ in test]
    baseline = sum(y for _,y in train)/len(train)
    brier = _brier(scores,labels)
    bins = [[(p,y) for p,y in zip(scores,labels) if i/5<=p<(i+1)/5]
            for i in range(5)]
    calibration = sum(len(group)/len(test)*abs(
        sum(p for p,_ in group)/len(group)-sum(y for _,y in group)/len(group))
        for group in bins if group)
    result.update({'testVisits':len(test),'brier':round(brier,4),
                   'baselineBrier':round(_brier([baseline]*len(test),labels),4),
                   'withoutOceanBrier':round(_brier(env_free_scores,labels),4),
                   'calibrationError':round(calibration,4)})
    spatial_scores = []
    spatial_baselines = []
    for area in areas:
        fit_rows = [(features,target) for _,name,features,target in usable if name!=area]
        held_rows = [(features,target) for _,name,features,target in usable if name==area]
        if len(held_rows)<20 or len({target for _,target in held_rows})<2:
            continue
        fit_model = _fit(fit_rows,FEATURES)
        held_labels = [target for _,target in held_rows]
        held_scores = [predict(fit_model,features) for features,_ in held_rows]
        base_rate = sum(target for _,target in fit_rows)/len(fit_rows)
        spatial_scores.extend((score-target)**2 for score,target in zip(held_scores,held_labels))
        spatial_baselines.extend((base_rate-target)**2 for target in held_labels)
    spatial_brier = sum(spatial_scores)/len(spatial_scores) if spatial_scores else None
    spatial_base = sum(spatial_baselines)/len(spatial_baselines) if spatial_baselines else None
    result['spatialBrier']=round(spatial_brier,4) if spatial_brier is not None else None
    result['spatialBaselineBrier']=round(spatial_base,4) if spatial_base is not None else None
    result['validated']=(brier+0.005<_brier([baseline]*len(test),labels)
                         and calibration<=.15 and spatial_brier is not None
                         and spatial_brier+0.005<spatial_base)
    result['oceanImprovedTest']=brier+0.002<_brier(env_free_scores,labels)
    if not result['validated']:
        result['reason']='The later-time and held-out-area tests have not both beaten simple baselines with acceptable calibration.'
    else:
        result['reason']='Validated for the vessel movement proxy only; whale presence is still unmeasured.'
        if include_model:
            result['model']=full
    return result


def fit_candidate(rows,names,kind='linear'):
    if kind=='ensemble':return {'kind':'ensemble','names':list(names),'models':[_fit(rows,names),fit_boosted(rows,names)]}
    return fit_boosted(rows,names) if kind=='boosted_trees' else _fit(rows,names)


def fit_boosted(rows,names,rounds=36):
    """Small regularized histogram trees; stdlib-only training and phone inference."""
    import bisect
    xs=[[float(f[name]) for name in names] for f,_ in rows];ys=[float(y) for _,y in rows]
    if not xs:raise ValueError('No training rows')
    if any(not math.isfinite(v) for row in xs for v in row) or any(not 0<=y<=1 for y in ys):raise ValueError('Invalid training values')
    thresholds=[]
    for j in range(len(names)):
        values=sorted({x[j] for x in xs})
        thresholds.append(sorted({(values[k-1]+values[k])/2 for q in range(1,16) if 0<(k:=len(values)*q//16)<len(values)}))
    bins=[bytearray(bisect.bisect_right(cuts,x[j]) for x in xs) for j,cuts in enumerate(thresholds)]
    n=len(xs);min_leaf=max(12,min(100,n//80));l2=8.;rate=(sum(ys)+.5)/(n+1);bias=math.log(rate/(1-rate))
    margins=[bias]*n;trees=[];importance=[0.]*len(names)
    for _ in range(rounds):
        ps=[sigmoid(v) for v in margins];gradient=[y-p for y,p in zip(ys,ps)];hessian=[max(.01,p*(1-p)) for p in ps]
        def tree(indices,depth):
            total_g=sum(gradient[i] for i in indices);total_h=sum(hessian[i] for i in indices)
            leaf=max(-2.,min(2.,total_g/(total_h+l2)))
            if depth==2 or len(indices)<2*min_leaf:return {'value':leaf}
            best=None;best_gain=.01
            for j,cuts in enumerate(thresholds):
                if not cuts:continue
                gs=[0.]*(len(cuts)+1);hs=[0.]*(len(cuts)+1);counts=[0]*(len(cuts)+1);column=bins[j]
                for i in indices:
                    b=column[i];gs[b]+=gradient[i];hs[b]+=hessian[i];counts[b]+=1
                lg=lh=0.;ln=0
                for b,cut in enumerate(cuts):
                    lg+=gs[b];lh+=hs[b];ln+=counts[b]
                    if ln<min_leaf or len(indices)-ln<min_leaf:continue
                    gain=lg*lg/(lh+l2)+(total_g-lg)**2/(total_h-lh+l2)-total_g**2/(total_h+l2)
                    if gain>best_gain:best_gain=gain;best=(j,b,cut)
            if best is None:return {'value':leaf}
            j,b,cut=best;importance[j]+=best_gain
            return {'feature':j,'threshold':cut,'left':tree([i for i in indices if bins[j][i]<=b],depth+1),
                    'right':tree([i for i in indices if bins[j][i]>b],depth+1)}
        fitted=tree(list(range(n)),0);trees.append(fitted)
        for i,x in enumerate(xs):margins[i]+=.12*_tree_value(fitted,x)
    return {'kind':'boosted_trees','names':list(names),'bias':bias,'learningRate':.12,'trees':trees,
            'trainingRows':n,'importance':{name:round(v,4) for name,v in zip(names,importance)},
            'configuration':{'rounds':rounds,'depth':2,'bins':16,'minLeaf':min_leaf,'l2':l2}}


def _tree_value(tree,values):
    while 'value' not in tree:
        tree=tree['left'] if values[tree['feature']]<=tree['threshold'] else tree['right']
    return tree['value']


def boosted_predict(model,features):
    values=[float(features[name]) for name in model['names']]
    return sigmoid(model['bias']+model['learningRate']*sum(_tree_value(tree,values) for tree in model['trees']))
