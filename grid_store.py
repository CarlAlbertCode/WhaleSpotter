"""Compact forecast arrays. Retain missing values without millions of Python floats."""
import array,gzip,json,math,sys
MAGIC=b'WSGRID1\n'

class Values:
    def __init__(self,values):self.data=values
    def __len__(self):return len(self.data)
    def __getitem__(self,index):
        if isinstance(index,slice):return [None if math.isnan(v) else v for v in self.data[index]]
        value=self.data[index]
        return None if math.isnan(value) else value
    def __iter__(self):return (None if math.isnan(v) else v for v in self.data)

def compact(values):return array.array('f',(float('nan') if v is None else v for v in values))

def read(path):
    with gzip.open(path,'rb') as source:
        if source.read(len(MAGIC))!=MAGIC:
            source.seek(0);result=json.load(source)
            for name,values in result['fields'].items():result['fields'][name]=Values(compact(values))
            return result
        result=json.loads(source.readline());lengths=result.pop('_fieldLengths');fields={}
        for name,count in lengths:
            raw=source.read(count*4)
            if len(raw)!=count*4:raise ValueError('Incomplete forecast array')
            values=array.array('f');values.frombytes(raw)
            if sys.byteorder!='little':values.byteswap()
            fields[name]=Values(values)
        result['fields']=fields
        return result

def write(path,result):
    fields=result['fields'];meta={k:v for k,v in result.items() if k!='fields'}
    meta['_fieldLengths']=[(k,len(v)) for k,v in fields.items()]
    with gzip.open(path,'wb') as target:
        target.write(MAGIC);target.write(json.dumps(meta,separators=(',',':')).encode()+b'\n')
        for values in fields.values():
            data=compact(values)
            if sys.byteorder!='little':data.byteswap()
            target.write(data.tobytes())
