"""Optional free GFW apparent fishing effort; dated evidence, never live fish positions."""
import csv,gzip,io,json,math,os,threading,urllib.error,urllib.parse,urllib.request,zipfile
from datetime import datetime,timedelta,timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
DATA=Path(__file__).resolve().parent/'data'
SOURCE='https://globalfishingwatch.org'
DATASET='public-global-fishing-effort:latest'
ENDPOINT='https://gateway.api.globalfishingwatch.org/v3/4wings/report'
_LOCK=threading.Lock()
LIMIT=12_000_000


def read(name):
    try:return json.loads((DATA/name).read_text())
    except (OSError,ValueError):return {}


def write(name,value):
    path=DATA/name;tmp=path.with_suffix('.new');tmp.write_text(json.dumps(value,separators=(',',':'),allow_nan=False));tmp.replace(path)


def token():return os.environ.get('GFW_API_TOKEN','').strip() or read('gfw_settings.json').get('token','')


def allowed():return read('gfw_settings.json').get('useAllowed') is True


def status():
    latest=read('gfw_latest.json');state=read('gfw_status.json')
    return {'configured':bool(token()),'useAllowed':allowed(),'status':state.get('status','not connected'),
            'retrievedAt':latest.get('retrievedAt'),'dataThrough':latest.get('dataThrough'),
            'nextAttempt':state.get('nextAttempt'),'resolutionDegrees':.01,'delayDays':4,'source':SOURCE,
            'cells':len(latest.get('cells',[]))}


def save_settings(obj):
    if not isinstance(obj,dict):raise ValueError('Invalid fishing settings')
    if obj.get('disconnect'):
        write('gfw_settings.json',{});write('gfw_status.json',{'status':'not connected'})
        return status()
    value=str(obj.get('token','')).strip()
    if not value or len(value)>6000 or any(c.isspace() for c in value):raise ValueError('Enter a valid API token')
    if obj.get('useAllowed') is not True:raise ValueError('Free access must allow your intended use')
    write('gfw_settings.json',{'token':value,'useAllowed':True})
    try:(DATA/'gfw_settings.json').chmod(0o600)
    except OSError:pass
    write('gfw_status.json',{'status':'waiting','nextAttempt':0})
    state=read('environment_status.json');state.pop('gfw',None);write('environment_status.json',state)
    return status()


def payload(now):
    end=(now-timedelta(days=4)).replace(hour=0,minute=0,second=0,microsecond=0)
    start=end-timedelta(days=14)
    query={'format':'CSV','spatial-resolution':'HIGH','temporal-resolution':'DAILY','group-by':'GEARTYPE',
           'datasets[0]':DATASET,'date-range':start.date().isoformat()+','+end.date().isoformat(),'spatial-aggregation':'false'}
    polygon={'type':'FeatureCollection','features':[{'type':'Feature','properties':{},'geometry':{'type':'Polygon',
        'coordinates':[[[15.5,68.5],[24.5,68.5],[24.5,71.2],[15.5,71.2],[15.5,68.5]]]}}]}
    return ENDPOINT+'?'+urllib.parse.urlencode(query),json.dumps({'geojson':polygon}).encode(),start,end


def parse(raw,start,end):
    if len(raw)>LIMIT:raise ValueError('Fishing report too large')
    contents=[]
    if raw.startswith(b'PK'):
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            files=[v for v in archive.infolist() if v.filename.lower().endswith(('.csv','.json')) and 'caveat' not in v.filename.lower()]
            if len(files)>8 or sum(v.file_size for v in files)>LIMIT:raise ValueError('Expanded fishing report too large')
            contents=[archive.read(v) for v in files]
    else:contents=[raw]
    aliases={'time range':'date','apparent fishing hours':'hours'}
    field_name=lambda v:aliases.get(str(v).strip().lower(),str(v).strip().lower())
    rows=[];recognized=False
    for content in contents:
        text=content.decode('utf-8-sig').strip()
        if text.startswith(('{','[')):
            obj=json.loads(text);items=obj.get('entries') if isinstance(obj,dict) else obj
            if isinstance(obj,dict) and (obj.get('nextOffset') or obj.get('total',0)>len(items or [])):raise ValueError('Incomplete fishing report')
            if not isinstance(items,list):continue
            recognized=True;rows.extend(items)
        else:
            reader=csv.DictReader(io.StringIO(text))
            names={field_name(v) for v in reader.fieldnames or []}
            if not {'lat','lon','hours','date'}<=names:continue
            recognized=True;rows.extend(reader)
    if not recognized or len(rows)>150000:raise ValueError('Unexpected fishing report schema or size')
    cells={}
    for rawrow in rows:
        if not isinstance(rawrow,dict):continue
        r={field_name(k):v for k,v in rawrow.items()}
        try:
            lat,lon,hours=float(r['lat']),float(r['lon']),float(r['hours'])
            date=datetime.fromisoformat(str(r['date']).replace('Z','+00:00'))
            if date.tzinfo is None:date=date.replace(tzinfo=timezone.utc)
            if not all(math.isfinite(v) for v in (lat,lon,hours)) or not (68.5<=lat<=71.2 and 15.5<=lon<=24.5 and 0<hours<=100000 and start<=date<end):continue
        except (ValueError,KeyError,TypeError):continue
        key=(round(lat,2),round(lon,2),date.date().isoformat(),str(r.get('geartype','unknown'))[:80])
        cells[key]=cells.get(key,0.)+hours
    return [{'lat':k[0],'lon':k[1],'date':k[2],'gear':k[3],'hours':round(v,4)} for k,v in sorted(cells.items())]


def retry_time(headers,now):
    value=headers.get('Retry-After','')
    try:delay=int(value)
    except ValueError:
        try:delay=(parsedate_to_datetime(value)-now).total_seconds()
        except (TypeError,ValueError,OverflowError):delay=3600
    return now.timestamp()+max(3600,delay)


def fetch(now):
    if not token() or not allowed():return {'status':'not connected'}
    if not _LOCK.acquire(blocking=False):return {'status':'busy'}
    try:
        previous=read('gfw_status.json')
        if previous.get('nextAttempt',0)>now.timestamp():return previous
        url,body,start,end=payload(now)
        request=urllib.request.Request(url,data=body,headers={'Authorization':'Bearer '+token(),
            'Content-Type':'application/json','Content-Language':'en-EN','Accept':'application/zip, text/csv, application/json','User-Agent':'WhaleSpotter/0.11'})
        try:
            with urllib.request.urlopen(request,timeout=105) as response:
                raw=response.read(LIMIT+1);cells=parse(raw,start,end)
                snapshot={'source':SOURCE,'dataset':DATASET,'datasetVersion':response.headers.get('x-datasets'),
                    'retrievedAt':now.isoformat(),'dataThrough':end.isoformat(),'dataFrom':start.isoformat(),
                    'resolutionDegrees':.01,'scope':'AIS apparent fishing effort, not catch or species','cells':cells}
                write('gfw_latest.json',snapshot)
            result={'status':'available','retrievedAt':now.isoformat(),'nextAttempt':now.timestamp()+86400}
        except urllib.error.HTTPError as exc:
            result={'status':'check access' if exc.code in (401,403) else 'temporarily unavailable',
                    'httpStatus':exc.code,'nextAttempt':retry_time(exc.headers,now) if exc.code in (429,503) else now.timestamp()+86400}
        except (OSError,ValueError,zipfile.BadZipFile):
            result={'status':'temporarily unavailable','nextAttempt':now.timestamp()+3600}
        write('gfw_status.json',result);return result
    finally:_LOCK.release()


def active(now):
    if not allowed() or not token():return []
    snap=read('gfw_latest.json')
    try:
        known=datetime.fromisoformat(snap['retrievedAt'])
        if not 0<=(now-known).total_seconds()<=14*86400:return []
    except (ValueError,KeyError):return []
    rows=[]
    for r in snap.get('cells',[]):
        try:age=(now-datetime.fromisoformat(r['date']).replace(tzinfo=timezone.utc)).total_seconds()/86400
        except (ValueError,KeyError):continue
        if 0<=age<=18:rows.append((r,age))
    return rows


def support(now):
    import run
    weights={}
    for r,age in active(now):
        if run.near_harbor(r['lat'],r['lon']) or run.in_tromso_exclusion(r['lat'],r['lon']):continue
        key=(round(r['lat']*100),round(r['lon']*100))
        weights[key]=weights.get(key,0)+min(24,r['hours'])*2**(-age/4)
    return {k:1-math.exp(-v/3) for k,v in weights.items()}


def map_data(now):
    return {'status':status(),'cells':[r for r,age in active(now)]}
