"""Build a native 800 m WAM lookup for the reachable sea grid (desktop only)."""
import gzip,json
import numpy as np
from scipy.spatial import cKDTree
import environment,habitat
URL='https://thredds.met.no/thredds/dodsC/fou-hi/mywavewam800n_curr_be'
def build():
    data=environment.ascii_query(URL,'latitude,longitude,depth')
    shape=data['latitude.latitude']['shape'];h,w=shape
    lat=np.array(data['latitude.latitude']['values']).reshape(shape);lon=np.array(data['longitude.longitude']['values']).reshape(shape)
    depth=np.array(data['depth.depth']['values']).reshape(shape)
    g=habitat.grid();coords=np.array([habitat.coordinate(c) for c in g['cells']])
    inside=(lat>=coords[:,0].min()-.03)&(lat<=coords[:,0].max()+.03)&(lon>=coords[:,1].min()-.08)&(lon<=coords[:,1].max()+.08)
    yy,xx=np.where(inside);y0,y1=int(yy.min()),int(yy.max());x0,x1=int(xx.min()),int(xx.max())
    sl=(slice(y0,y1+1),slice(x0,x1+1));a=lat[sl].ravel();b=lon[sl].ravel();d=depth[sl].ravel()
    tree=cKDTree(np.column_stack([a*111.2,b*38]));dist,idx=tree.query(coords*np.array([111.2,38]))
    mapping=[[c[0],c[1],int(i)] for c,i,r in zip(g['cells'],idx,dist) if r<=.8 and d[i]>0]
    result={'url':URL,'nativeResolutionM':800,'y0':y0,'y1':y1,'x0':x0,'x1':x1,'width':x1-x0+1,'height':y1-y0+1,'mapping':mapping,'depth':[float(v) if 0<v<12000 else None for v in d]}
    with gzip.open('data/wave_grid.bin','wt') as f:json.dump(result,f,separators=(',',':'))
    print({'mapped':len(mapping),'shape':[result['height'],result['width']]})
if __name__=='__main__':build()
