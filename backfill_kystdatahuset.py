#!/usr/bin/env python3
"""Courteously backfill public AIS for checked boats from Kystdatahuset."""
import argparse
import json
import re
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone

import run

URL = 'https://kystdatahuset.kystverket.no/ws/api/ais/positions/for-mmsis-time'
SOURCE = 'Kystdatahuset historical AIS'
LAST_FETCH = 0.0
REQUEST_DELAY = 3.0
MISSING_PARTITIONS = set()


class MissingPartition(ValueError):
    def __init__(self, day):
        self.day = day
        super().__init__('Provider has no AIS partition for '+day.isoformat())


def pace():
    global LAST_FETCH
    pause = REQUEST_DELAY - (time.monotonic()-LAST_FETCH)
    if pause > 0:
        time.sleep(pause)
    LAST_FETCH = time.monotonic()


def fetch(mmsi, first, last):
    body = json.dumps({'mmsiIds':[mmsi],
                       'start':first.strftime('%Y%m%d0000'),
                       'end':last.strftime('%Y%m%d2359')}).encode('utf-8')
    request = urllib.request.Request(URL,data=body,headers={
        'Content-Type':'application/json','Accept':'application/json',
        'User-Agent':'WhaleSpotter/3.0 (+https://github.com/CarlAlbertCode/WhaleSpotter)'})
    for attempt in range(3):
        try:
            pace()
            with urllib.request.urlopen(request,timeout=90) as response:
                raw = response.read(45*1024*1024+1)
            if len(raw)>45*1024*1024:
                raise ValueError('Response too large; request a shorter period')
            result = json.loads(raw)
            if result.get('success') is not True:
                missing = re.search(r'ais_(\d{8}).*does not exist',
                                    str(result.get('msg','')),re.DOTALL)
                if missing:
                    raise MissingPartition(date.fromisoformat(
                        missing.group(1)[:4]+'-'+missing.group(1)[4:6]+'-'+missing.group(1)[6:]))
            if result.get('success') is not True or not isinstance(result.get('data'),list):
                raise ValueError('Provider did not complete this period')
            return result['data']
        except urllib.error.HTTPError as exc:
            if exc.code not in (429,500,502,503,504) or attempt==2:
                raise
            retry = exc.headers.get('Retry-After')
            try: pause = max(10,min(180,int(retry)))
            except (TypeError,ValueError): pause = 20*(attempt+1)
            time.sleep(pause)
        except (TimeoutError,urllib.error.URLError):
            if attempt==2:
                raise
            time.sleep(20*(attempt+1))


def fetch_with_gaps(mmsi,first,last):
    known = next((day for day in sorted(MISSING_PARTITIONS) if first<=day<=last),None)
    try:
        if known is None:
            return fetch(mmsi,first,last), []
        raise MissingPartition(known)
    except MissingPartition as error:
        day = error.day
        if not first <= day <= last:
            raise
        MISSING_PARTITIONS.add(day)
        raw, gaps = [], [day]
        for start, end in ((first,day-timedelta(days=1)),
                           (day+timedelta(days=1),last)):
            if start <= end:
                part, missing = fetch_with_gaps(mmsi,start,end)
                raw.extend(part)
                gaps.extend(missing)
        return raw, sorted(set(gaps))


def ingest(mmsi,name,raw):
    rows=[]
    for item in raw:
        try:
            if int(item[0])!=mmsi:
                continue
            lon,lat=float(item[2]),float(item[3])
            if not run.sea_point(lat,lon):
                continue
            when=run.timestamp(item[1])
            if not when:
                continue
            speed=float(item[5]) if item[5] is not None else None
            rows.append((mmsi,when,lat,lon,speed,name,'whale',SOURCE))
        except (IndexError,TypeError,ValueError):
            continue
    added=0
    for i in range(0,len(rows),5000):
        added+=run.store(rows[i:i+5000])
    return len(rows),added


def backfill(first,last,delay=3.0,max_requests=None):
    global REQUEST_DELAY
    REQUEST_DELAY = delay
    with run.connect() as con:
        con.execute('''CREATE TABLE IF NOT EXISTS historic_fetches (
            source TEXT NOT NULL,mmsi INTEGER NOT NULL,first_day TEXT NOT NULL,
            last_day TEXT NOT NULL,received INTEGER NOT NULL,in_region INTEGER NOT NULL,
            added INTEGER NOT NULL,completed_at TEXT NOT NULL,
            PRIMARY KEY(source,mmsi,first_day,last_day))''')
        con.execute('''CREATE TABLE IF NOT EXISTS historic_gaps (
            source TEXT NOT NULL,mmsi INTEGER NOT NULL,day TEXT NOT NULL,
            observed_at TEXT NOT NULL,PRIMARY KEY(source,mmsi,day))''')
    completed=0
    boats=[(int(key),boat['name']) for key,boat in run.fleet().items()
           if boat.get('verified') or boat.get('reviewed')]
    day=first
    while day<=last:
        end=min(day+timedelta(days=6),last)
        for mmsi,name in boats:
            with run.connect() as con:
                exists=con.execute('''SELECT 1 FROM historic_fetches WHERE
                    source=? AND mmsi=? AND first_day=? AND last_day=?''',
                    (SOURCE,mmsi,day.isoformat(),end.isoformat())).fetchone()
            if exists:
                continue
            if max_requests is not None and completed>=max_requests:
                return completed
            try:
                raw,gaps=fetch_with_gaps(mmsi,day,end)
                in_region,added=ingest(mmsi,name,raw)
                with run.connect() as con:
                    if not gaps:
                        con.execute('''INSERT INTO historic_fetches VALUES(?,?,?,?,?,?,?,?)''',
                            (SOURCE,mmsi,day.isoformat(),end.isoformat(),len(raw),in_region,
                             added,datetime.now(timezone.utc).isoformat()))
                        con.execute('''DELETE FROM historic_gaps WHERE source=? AND mmsi=?
                            AND day BETWEEN ? AND ?''',(SOURCE,mmsi,day.isoformat(),end.isoformat()))
                    else:
                        con.executemany('''INSERT INTO historic_gaps VALUES(?,?,?,?)
                            ON CONFLICT(source,mmsi,day) DO UPDATE SET observed_at=excluded.observed_at''',
                            [(SOURCE,mmsi,gap.isoformat(),datetime.now(timezone.utc).isoformat())
                             for gap in gaps])
                print(day,end,name,'received',len(raw),'region',in_region,
                      'new',added,'missing',[gap.isoformat() for gap in gaps],flush=True)
            except (OSError,ValueError,urllib.error.URLError) as exc:
                print(day,end,name,'unavailable',type(exc).__name__,flush=True)
            completed+=1
        day=end+timedelta(days=1)
    return completed


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--start',type=date.fromisoformat,required=True)
    parser.add_argument('--end',type=date.fromisoformat,required=True)
    parser.add_argument('--delay',type=float,default=3.0)
    parser.add_argument('--max-requests',type=int)
    args=parser.parse_args()
    if args.end<args.start or args.end>=date.today():
        parser.error('Choose past dates in chronological order')
    if args.delay<2:
        parser.error('Use at least two seconds between requests')
    print('Requests completed:',backfill(args.start,args.end,args.delay,args.max_requests))
