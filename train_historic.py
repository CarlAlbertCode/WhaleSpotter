#!/usr/bin/env python3
"""Train a time-tested spatial model for future vessel encounter proxies.

Each sample is one 5 km visited cell over a six-hour window. AIS samples from
the same day stay in the same split. This does not train whale presence.
"""
import json
import math
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import predictive_model
import run

LAT_STEP = 5/111.2
LON_STEP = 5/(111.2*math.cos(math.radians(70)))
NAMES = ('latitude','longitude','season_sin','season_cos','hour_sin',
         'hour_cos','prior_tour_visits_24h','prior_encounters_24h',
         'prior_encounters_7d','prior_encounters_14d',
         'prior_tour_visit_slots_14d',
         'daylight_hours','recent_encounter_rate','recent_activity_change')
LONG_HISTORY = {'prior_encounters_7d','prior_encounters_14d',
                'prior_tour_visit_slots_14d'}


def cell(lat,lon):
    return (math.floor((lat-run.BOUNDS[0])/LAT_STEP),
            math.floor((lon-run.BOUNDS[2])/LON_STEP))


def center(key):
    return (run.BOUNDS[0]+(key[0]+.5)*LAT_STEP,
            run.BOUNDS[2]+(key[1]+.5)*LON_STEP)


def features_for(slot, place, visits_by_slot, proxies_by_slot, nearby_cache=None):
    lat, lon = center(place)
    nearby_cache = nearby_cache if nearby_cache is not None else {}
    if place not in nearby_cache:
        nearby_cache[place] = [(place[0]+a, place[1]+b)
                               for a in range(-3, 4) for b in range(-3, 4)
                               if run.haversine((lat, lon), center((place[0]+a, place[1]+b))) <= 10]
    nearby = nearby_cache[place]
    earlier_visits = set()
    for step in range(1, 5):
        previous = visits_by_slot.get(slot-timedelta(hours=6*step), {})
        for neighbor in nearby:
            earlier_visits.update(previous.get(neighbor, ()))
    def proxy_count(steps):
        return sum(proxies_by_slot.get(slot-timedelta(hours=6*step), {}).get(neighbor, 0)
                   for step in steps for neighbor in nearby)
    visit_slots = 0
    for step in range(1, 57):
        previous = visits_by_slot.get(slot-timedelta(hours=6*step), {})
        nearby_boats = set()
        for neighbor in nearby:
            nearby_boats.update(previous.get(neighbor, ()))
        visit_slots += len(nearby_boats)
    day = slot.timetuple().tm_yday
    declination = math.radians(23.44)*math.sin(2*math.pi*(day-80)/365.25)
    daylight = 24/math.pi*math.acos(max(-1,min(1,-math.tan(math.radians(lat))*math.tan(declination))))
    recent_count = proxy_count(range(1,5))
    week_count = proxy_count(range(1,29))
    return {'latitude': lat, 'longitude': lon,
            'daylight_hours': daylight,
            'recent_encounter_rate': min(1, proxy_count(range(1,57))/max(1,visit_slots)),
            'recent_activity_change': max(-10,min(10,recent_count-(week_count-recent_count)/6)),
            'season_sin': math.sin(2*math.pi*day/365.25),
            'season_cos': math.cos(2*math.pi*day/365.25),
            'hour_sin': math.sin(2*math.pi*slot.hour/24),
            'hour_cos': math.cos(2*math.pi*slot.hour/24),
            'prior_tour_visits_24h': min(10, len(earlier_visits)),
            'prior_encounters_24h': min(10, proxy_count(range(1, 5))),
            'prior_encounters_7d': min(20, proxy_count(range(1, 29))),
            'prior_encounters_14d': min(30, proxy_count(range(1, 57))),
            'prior_tour_visit_slots_14d': min(50, visit_slots)}


def make_samples(include_context=False):
    registry = None
    groups = {}
    visits_by_slot = defaultdict(lambda: defaultdict(set))
    proxies_by_slot = defaultdict(lambda: defaultdict(int))
    event_count = proxy_count = track_count = 0
    positions_by_year = defaultdict(int)
    proxies_by_year = defaultdict(int)
    first_position = last_position = None
    daily_rows = []
    daily_key = None
    last_minute = None
    proxy_points = {}

    def finish_day():
        nonlocal event_count, proxy_count
        if not daily_rows:
            return
        events = run.events_from_points(daily_rows, registry)
        event_count += len(events)
        for event in events:
            if not event['encounterProxy']:
                continue
            when = datetime.fromisoformat(event['day']+'T'+event['time']+':00+00:00')
            slot = when.replace(hour=when.hour//6*6,minute=0,second=0,microsecond=0)
            place = cell(event['lat'], event['lon'])
            proxies_by_slot[slot][place] += 1
            if place not in proxy_points or when > proxy_points[place][0]:
                proxy_points[place] = (when, event['lat'], event['lon'])
            proxy_count += 1
            proxies_by_year[event['day'][:4]] += 1

    with run.connect() as con:
        cursor = con.execute('''SELECT mmsi,ts,lat,lon,speed,vessel FROM positions
            ORDER BY mmsi,ts''')
        for row in cursor:
            if run.in_tromso_exclusion(row[2], row[3]) or run.near_harbor(row[2], row[3]):
                continue
            minute = (row[0],row[1][:16])
            if minute == last_minute:
                continue
            last_minute = minute
            key = (row[0],row[1][:10])
            if daily_key is not None and key != daily_key:
                finish_day()
                daily_rows = []
            daily_key = key
            daily_rows.append(row)
            first_position = min(first_position,row[1]) if first_position else row[1]
            last_position = max(last_position,row[1]) if last_position else row[1]
            track_count += 1
            positions_by_year[row[1][:4]] += 1
            when = datetime.fromisoformat(row[1].replace('Z','+00:00'))
            slot = when.replace(hour=when.hour//6*6,minute=0,second=0,microsecond=0)
            place = cell(row[2],row[3])
            group_key = (slot,place,row[0])
            prior = groups.get(group_key)
            groups[group_key] = (prior[0],when,prior[2]+1) if prior else (when,when,1)
            visits_by_slot[slot][place].add(row[0])
        finish_day()
    effort = set()
    for (slot,place,mmsi),(first,last,count) in groups.items():
        if count>=4 and (last-first).total_seconds()>=600:
            effort.add((slot,place))
    del groups
    marine_cells = {place for _, place in effort}
    samples = []
    nearby_cache = {}
    for slot,place in sorted(effort):
        outcome = int(proxies_by_slot.get(slot,{}).get(place,0)>0)
        features = features_for(slot, place, visits_by_slot, proxies_by_slot, nearby_cache)
        samples.append((slot,features,outcome))
    counts = {'source':'Public BarentsWatch and Kystdatahuset historic AIS plus locally collected AIS',
                    'firstPosition':first_position,
                    'lastPosition':last_position,
                    'trackPositions':track_count,'stopEvents':event_count,
                    'encounterProxies':proxy_count,'visitedCells':len(effort),
                    'positionsByYear':dict(sorted(positions_by_year.items())),
                    'proxiesByYear':dict(sorted(proxies_by_year.items())),
                    'visitedCellsByYear':{str(year):sum(slot.year==year for slot,_ in effort)
                                          for year in sorted({slot.year for slot,_ in effort})}}
    if include_context:
        return samples, counts, {'visits':visits_by_slot, 'proxies':proxies_by_slot,
                                 'marine_cells':marine_cells,
                                 'proxy_points':proxy_points}
    return samples, counts


def augment_targets(rows):
    """Local mixup: interpolate training inputs AND soft targets, never held-out rows.

    Pairs share a small geographic bin and a similar season. Originals retain
    full weight; one synthetic example is added per pair. No new sightings.
    """
    groups = defaultdict(list)
    for features, label in rows:
        key = (round(features['latitude']/.05), round(features['longitude']/.15),
               round(features['season_sin']*3), round(features['season_cos']*3))
        groups[key].append((features,label))
    output = list(rows)
    for group in groups.values():
        for i in range(0,len(group)-1,2):
            a,ya = group[i]
            b,yb = group[i+1]
            output.append(({name:.8*a[name]+.2*b[name] for name in NAMES},.8*ya+.2*yb))
    return output


def reliability_bins(scores, labels):
    bins = []
    for index in range(5):
        values = [y for p,y in zip(scores,labels) if min(4,int(p*5))==index]
        n = len(values)
        if not n:
            bins.append({'samples':0,'low':0,'high':100})
            continue
        rate = sum(values)/n
        denom = 1+1.96**2/n
        middle = (rate+1.96**2/(2*n))/denom
        half = 1.96*math.sqrt(rate*(1-rate)/n+1.96**2/(4*n*n))/denom
        bins.append({'samples':n,'low':round(100*max(0,middle-half)),
                     'high':round(100*min(1,middle+half))})
    return bins


def evaluate(samples):
    days = sorted({slot.date() for slot,_,_ in samples})
    if len(days)<8:
        return {'validated':False,'reason':'Need at least eight separate days.'}
    cutoff = days[int(len(days)*.75)]
    train = [(features,label) for slot,features,label in samples if slot.date()<cutoff]
    test = [(features,label) for slot,features,label in samples if slot.date()>=cutoff]
    if not train or not test or len({y for _,y in train})<2 or len({y for _,y in test})<2:
        return {'validated':False,'reason':'Both train and later test need each outcome.'}
    # Choose augmentation using an inner chronological split, before the final test.
    inner_cut = days[max(1,int(len(days)*.55))]
    inner_train = [(f,y) for slot,f,y in samples if slot.date()<inner_cut]
    inner_test = [(f,y) for slot,f,y in samples if inner_cut<=slot.date()<cutoff]
    augmentation=False;model_kind='linear';inner_scores={}
    if inner_train and inner_test and len({y for _,y in inner_train})==2:
        fitted_candidates={}
        for kind in ('linear','boosted_trees'):
            for enabled in (False,True):
                fitted=predictive_model.fit_candidate(augment_targets(inner_train) if enabled else inner_train,NAMES,kind)
                fitted_candidates[kind+':'+str(enabled)]=fitted
                inner_scores[kind+':'+str(enabled)]=predictive_model._brier(
                    [predictive_model.predict(fitted,f) for f,_ in inner_test],[y for _,y in inner_test])
        for enabled in (False,True):
            fitted={'kind':'ensemble','models':[fitted_candidates[k+':'+str(enabled)] for k in ('linear','boosted_trees')]}
            inner_scores['ensemble:'+str(enabled)]=predictive_model._brier([predictive_model.predict(fitted,f) for f,_ in inner_test],[y for _,y in inner_test])
        choice=min(inner_scores,key=inner_scores.get)
        if inner_scores[choice]+.001<inner_scores['linear:False']:
            model_kind,flag=choice.split(':');augmentation=flag=='True'
    model=predictive_model.fit_candidate(augment_targets(train) if augmentation else train,NAMES,model_kind)
    short=predictive_model.fit_candidate(train,tuple(name for name in NAMES if name not in LONG_HISTORY),model_kind)
    scores = [predictive_model.predict(model,features) for features,_ in test]
    short_scores = [predictive_model.predict(short,features) for features,_ in test]
    labels = [label for _,label in test]
    baseline = sum(y for _,y in train)/len(train)
    full_brier = predictive_model._brier(scores,labels)
    base_brier = predictive_model._brier([baseline]*len(test),labels)
    linear_reference=model['models'][0] if model_kind=='ensemble' and not augmentation else predictive_model._fit(train,NAMES) if model_kind!='linear' or augmentation else model
    linear_brier=predictive_model._brier([predictive_model.predict(linear_reference,f) for f,_ in test],labels)
    candidate_kind=model_kind;candidate_brier=full_brier
    # Fixed champion gate: do not replace the linear model with a worse challenger.
    if model_kind!='linear' and full_brier+.001>=linear_brier:
        model_kind='linear';augmentation=False;model=linear_reference
        scores=[predictive_model.predict(model,f) for f,_ in test];full_brier=linear_brier
        short=predictive_model._fit(train,tuple(name for name in NAMES if name not in LONG_HISTORY))
        short_scores=[predictive_model.predict(short,f) for f,_ in test]
    spatial_errors, spatial_baselines = [], []
    for east in (False, True):
        fit_rows = [(f,y) for f,y in train if (f['longitude'] >= 21.3) != east]
        held_rows = [(f,y) for f,y in test if (f['longitude'] >= 21.3) == east]
        if len(fit_rows)<50 or len(held_rows)<20 or len({y for _,y in held_rows})<2:
            continue
        held_model = predictive_model.fit_candidate(augment_targets(fit_rows) if augmentation else fit_rows,NAMES,model_kind)
        rate = sum(y for _,y in fit_rows)/len(fit_rows)
        for features,label in held_rows:
            spatial_errors.append((predictive_model.predict(held_model,features)-label)**2)
            spatial_baselines.append((rate-label)**2)
    spatial_brier = sum(spatial_errors)/len(spatial_errors) if spatial_errors else None
    spatial_base = sum(spatial_baselines)/len(spatial_baselines) if spatial_baselines else None
    passed = bool(len(days)>=20 and len(test)>=40 and full_brier+.005<base_brier
                  and spatial_brier is not None and spatial_brier+.005<spatial_base)
    return {'validated':passed,'modelKind':model_kind,
            'candidateKind':candidate_kind,'candidateBrier':round(candidate_brier,4),
            'nonlinearPromoted':model_kind!='linear',
            'promotionRule':'A nonlinear candidate must also beat the fixed linear reference by 0.001 Brier on the promotion holdout.',
            'modelSelection':'linear, depth-2 boosted trees or their fixed equal-weight ensemble; inner chronological holdout only',
            'augmentation':{'method':'local supervised mixup with soft targets',
                            'selected':augmentation,'selection':'inner chronological holdout only',
                            'innerBrier':inner_scores},
            'reliabilityBins':reliability_bins(scores,labels),
            'spatialBrier':round(spatial_brier,4) if spatial_brier is not None else None,
            'spatialBaselineBrier':round(spatial_base,4) if spatial_base is not None else None,
            'spatialValidated':bool(spatial_brier is not None and spatial_brier+.005<spatial_base),
            'target':'vessel stop/circle within a visited cell and six hours',
            'notWhalePresence':True,'trainDays':sum(day<cutoff for day in days),
            'testDays':sum(day>=cutoff for day in days),
            'trainThrough':(cutoff-timedelta(days=1)).isoformat(),
            'testFrom':cutoff.isoformat(),'testThrough':days[-1].isoformat(),
            'trainCells':len(train),'testCells':len(test),
            'trainPositive':sum(y for _,y in train),'testPositive':sum(labels),
            'brier':round(full_brier,4),'baselineBrier':round(base_brier,4),'linearReferenceBrier':round(linear_brier,4),
            'shortWindowBrier':round(predictive_model._brier(short_scores,labels),4),
            'longWindowImprovedTest':full_brier+.002<
                predictive_model._brier(short_scores,labels),
            'reason':('Passed later-day and held-out-region baselines for vessel movement only.'
                      if passed else 'Needs 20 days, 40 later cells, and better Brier scores in time and held-out-region tests.')}


def model_candidates(model, context, at=None, limit=20):
    at = at or datetime.now(timezone.utc)
    slot = at.replace(hour=at.hour//6*6, minute=0, second=0, microsecond=0)
    nearby_cache = {}
    scored = []
    for place in context['marine_cells'] & context['proxy_points'].keys():
        _, lat, lon = context['proxy_points'][place]
        if run.in_tromso_exclusion(lat, lon) or run.near_harbor(lat, lon):
            continue
        features = features_for(slot, place, context['visits'], context['proxies'],
                                nearby_cache)
        estimate = predictive_model.predict(model, features)
        scored.append({'lat':round(lat, 5), 'lon':round(lon, 5),
                       'modelScore':round(estimate*100, 1),
                       'priorEncounters14d':features['prior_encounters_14d'],
                       'priorTourVisitSlots14d':features['prior_tour_visit_slots_14d']})
    selected = []
    for item in sorted(scored, key=lambda row: -row['modelScore']):
        if any(run.haversine((item['lat'],item['lon']), (other['lat'],other['lon'])) < 8
               for other in selected):
            continue
        selected.append(item)
        if len(selected) >= limit:
            break
    return selected


def train_and_save():
    samples, counts, context = make_samples(include_context=True)
    import habitat_transfer
    transfer = habitat_transfer.train_and_save(samples, counts)
    evaluation = evaluate(samples)
    generated = datetime.now(timezone.utc).isoformat()
    report = {'generatedAt':generated,
              'method':'5 km visited cells, six-hour outcomes, later days held out',
              'data':counts, 'evaluation':evaluation, 'habitatTransfer':transfer}
    if evaluation['validated']:
        training = [(features,label) for _,features,label in samples]
        if evaluation.get('augmentation',{}).get('selected'):
            training = augment_targets(training)
        model = predictive_model.fit_candidate(training, NAMES,evaluation.get('modelKind','linear'))
        artifact = {'generatedAt':generated, 'target':evaluation['target'],
                    'evaluation':evaluation, 'model':model,
                    'candidateAreas':model_candidates(model, context)}
        issued = datetime.fromisoformat(generated)
        artifact['forecastAreas'] = {str(hour): model_candidates(
            model, context, issued + timedelta(hours=hour)) for hour in range(25)}
        target = run.DATA / 'historic_spatial_model.json'
        temporary = target.with_suffix('.tmp')
        temporary.write_text(json.dumps(artifact, ensure_ascii=False), encoding='utf-8')
        temporary.replace(target)
        report['rankedCandidateAreas'] = len(artifact['candidateAreas'])
    target = run.DATA / 'historic_model_report.json'
    temporary = target.with_suffix('.tmp')
    temporary.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding='utf-8')
    temporary.replace(target)
    return report


if __name__ == '__main__':
    print(json.dumps(train_and_save(), indent=2))
