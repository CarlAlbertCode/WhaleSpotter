"""Build the bundled sea mask and approximate water-route distances (desktop only).

Input: three EMODnet WCS mean-depth subsets in /tmp/whale-depth-{0,1,2}.tif.
Coordinates/resolution are recorded in the output; negative values are sea floor.
"""
import base64
import gzip
import heapq
import json
import math
import urllib.request
import urllib.parse
from pathlib import Path
import numpy as np
import rasterio
from scipy.ndimage import label, maximum_filter, minimum_filter, uniform_filter


def build():
    arrays = []
    for i in range(3):
        path=Path(f'/tmp/whale-depth-{i}.tif')
        if not path.exists():
            params={'service':'wcs','version':'1.0.0','request':'GetCoverage',
                    'coverage':'emodnet:mean','crs':'EPSG:4326',
                    'BBOX':f'{15.5+3*i},68.5,{18.5+3*i},71.2','format':'image/tiff',
                    'interpolation':'nearest','resx':'.006','resy':'.002'}
            url='https://ows.emodnet-bathymetry.eu/wcs?'+urllib.parse.urlencode(params)
            with urllib.request.urlopen(url,timeout=55) as response:blob=response.read()
            if blob[:2] not in (b'II',b'MM'):raise ValueError('Provider did not return a TIFF')
            path.write_bytes(blob)
        with rasterio.open(path) as raster:
            assert raster.shape==(1350,500) and abs(raster.bounds.left-(15.5+3*i))<1e-5
            arrays.append(raster.read(1))
    raw = np.concatenate(arrays, axis=1)
    h,w = raw.shape
    blocks = raw.reshape(h//2,2,w//2,2)
    sea = np.all(np.isfinite(blocks) & (blocks < -2), axis=(1,3))
    components,count=label(sea)
    sizes=np.bincount(components.ravel());sizes[0]=0
    sea &= components==int(np.argmax(sizes))
    depth = -blocks.mean(axis=(1,3))
    h,w = sea.shape
    north,west,dy,dx = 71.2,15.5,.004,.012
    origin = (69.649,18.965)
    ys,xs = np.where(sea)
    distance = ((north-(ys+.5)*dy-origin[0])*111.2)**2+((west+(xs+.5)*dx-origin[1])*38.6)**2
    k=int(np.argmin(distance));start=(int(ys[k]),int(xs[k]))
    dist=np.full((h,w),np.inf);dist[start]=math.sqrt(float(distance[k]))
    queue=[(dist[start],*start)]
    maximum=25*1.852*3.5
    while queue:
        d,y,x=heapq.heappop(queue)
        if d!=dist[y,x]:continue
        for a,b in ((1,0),(-1,0),(0,1),(0,-1),(1,1),(1,-1),(-1,1),(-1,-1)):
            yy,xx=y+a,x+b
            if not (0<=yy<h and 0<=xx<w) or not sea[yy,xx]:continue
            if a and b and not (sea[y,xx] and sea[yy,x]):continue
            length=math.hypot(a*dy*111.2,b*dx*111.2*math.cos(math.radians(north-(y+.5)*dy)))
            nd=d+length
            if nd<=maximum and nd<dist[yy,xx]:
                dist[yy,xx]=nd;heapq.heappush(queue,(nd,yy,xx))
    high=maximum_filter(np.where(sea,depth,-np.inf),size=9,mode='nearest')
    low=minimum_filter(np.where(sea,depth,np.inf),size=9,mode='nearest')
    relief=high-low
    openness=uniform_filter(sea.astype(float),size=15,mode='constant')
    slope=np.zeros_like(depth)
    for a,b in ((1,0),(-1,0),(0,1),(0,-1)):
        neighbor=np.roll(depth,(a,b),(0,1));wet=np.roll(sea,(a,b),(0,1))&sea
        if a>0:wet[:a,:]=False
        if a<0:wet[a:,:]=False
        if b>0:wet[:,:b]=False
        if b<0:wet[:,b:]=False
        slope=np.maximum(slope,np.where(wet,np.abs(neighbor-depth)/.45,0))
    ys,xs=np.where(np.isfinite(dist))
    cells=[[int(y),int(x),round(float(depth[y,x])),round(float(dist[y,x]),2),round(float(slope[y,x]),1),round(float(relief[y,x])),round(float(openness[y,x]),3)] for y,x in zip(ys,xs)]
    result={'north':north,'west':west,'dy':dy,'dx':dx,'height':h,'width':w,
            'origin':list(origin),'speedKnots':25,'maxHours':3.5,
            'source':'EMODnet Bathymetry mean depth WCS, retrieved 2026-11-05',
            'sourceUrl':'https://emodnet.ec.europa.eu/en/bathymetry',
            'routeMethod':'8-neighbor water-grid route; no diagonal land crossings; approximate, not navigation',
            'terrainMethod':'approximate maximum cardinal slope m/km; 9-cell depth relief; 15-cell sea fraction',
            'seaMask':base64.b64encode(np.packbits(sea.ravel()).tobytes()).decode(),
            'fields':['row','column','depthM','waterRouteKm','slopeMPerKm','reliefM','seaFraction'],'cells':cells}
    with gzip.open(Path('data/ocean_grid.bin'),'wt',encoding='utf-8') as f:json.dump(result,f,separators=(',',':'))
    print({'waterCells':len(cells),'routeLimitKm':maximum,'originSnapKm':round(float(dist[start]),3)},flush=True)


if __name__=='__main__':build()
