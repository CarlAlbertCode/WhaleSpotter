#!/usr/bin/env python3
"""Import available BarentsWatch history for reviewed tour boats into local SQLite."""
import argparse
import json
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

import run


def fetch_track(mmsi, start, end):
    url = (f'https://historic.ais.barentswatch.no/v1/historic/tracks/{mmsi}/'
           f'{start:%Y-%m-%dT%H:%M:%SZ}/{end:%Y-%m-%dT%H:%M:%SZ}')
    request = urllib.request.Request(url, headers={
        'Accept': 'application/json',
        'User-Agent': 'WhaleSpotter/3.0 (+https://github.com/CarlAlbertCode/WhaleSpotter)'})
    request.add_unredirected_header('Authorization', 'Bearer ' + run.barentswatch_token())
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=90) as response:
                blob = response.read(40*1024*1024+1)
            break
        except urllib.error.HTTPError as exc:
            if exc.code == 401 and attempt == 0:
                run.BARENTSWATCH_TOKEN.update(value=None, expires=0.0)
                request.add_unredirected_header('Authorization', 'Bearer ' + run.barentswatch_token())
                continue
            if exc.code not in (429,503) or attempt == 2:
                raise
            retry = exc.headers.get('Retry-After')
            try: pause = max(10,min(180,int(retry)))
            except (TypeError,ValueError): pause = 20*(attempt+1)
            time.sleep(pause)
    if len(blob)>40*1024*1024:
        raise ValueError('Historic response too large; request a shorter window')
    data = json.loads(blob)
    if not isinstance(data, list):
        raise ValueError('Unexpected historic AIS response')
    return data


def ingest_track(mmsi, name, records):
    rows = []
    for item in records:
        try:
            if int(item['mmsi']) != mmsi:
                continue
            lat,lon = float(item['latitude']),float(item['longitude'])
            if not run.sea_point(lat,lon):
                continue
            when = run.timestamp(item.get('msgtime'))
            if not when:
                continue
            speed = item.get('speedOverGround')
            speed = float(speed) if speed is not None else None
            rows.append((mmsi,when,lat,lon,speed,name,'whale','BarentsWatch historic AIS'))
        except (KeyError,TypeError,ValueError):
            continue
    added = 0
    for offset in range(0,len(rows),5000):
        added += run.store(rows[offset:offset+5000])
    return {'received':len(records),'inRegion':len(rows),'added':added}


def backfill(days=13):
    if not run.barentswatch_configured():
        raise RuntimeError('BarentsWatch client credentials are needed in local .env')
    end = datetime.now(timezone.utc).replace(microsecond=0)
    start = end-timedelta(days=days)
    summary = {'from':start.isoformat(),'to':end.isoformat(),'vessels':{}}
    for key,boat in run.fleet().items():
        if not (boat.get('verified') or boat.get('reviewed')):
            continue
        mmsi = int(key)
        try:
            result = ingest_track(mmsi,boat['name'],fetch_track(mmsi,start,end))
            summary['vessels'][key] = {'name':boat['name'],**result}
            with run.connect() as con:
                con.execute('''INSERT OR REPLACE INTO historic_fetches
                    VALUES(?,?,?,?,?,?,?,?)''',
                    ('BarentsWatch historic AIS',mmsi,start.date().isoformat(),
                     end.date().isoformat(),result['received'],result['inRegion'],
                     result['added'],datetime.now(timezone.utc).isoformat()))
            print(boat['name'],result,flush=True)
        except (OSError,ValueError,urllib.error.URLError) as exc:
            summary['vessels'][key] = {'name':boat['name'],'error':type(exc).__name__+': '+str(exc)}
            print(boat['name'],'unavailable:',type(exc).__name__,flush=True)
        time.sleep(2)
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--days',type=int,default=13)
    args = parser.parse_args()
    if not 1<=args.days<=13:
        parser.error('Choose 1 to 13 days')
    result = backfill(args.days)
    print('Total new positions:',sum(v.get('added',0) for v in result['vessels'].values()))
