"""Build a wider prey domain; never change the tour heatmap or its route distances."""
import base64,gzip,heapq,json,math
from pathlib import Path
import numpy as np
import rasterio
import habitat
from build_environment_grid import make_grid


def build(buffer_km=75):
    g=habitat.grid();local=habitat.cells_by_key()
    sea=np.unpackbits(np.frombuffer(base64.b64decode(g['seaMask']),dtype=np.uint8))[:g['height']*g['width']].reshape(g['height'],g['width']).astype(bool)
    distance=np.full(sea.shape,np.inf);queue=[]
    for y,x in local:distance[y,x]=0.;queue.append((0.,y,x))
    heapq.heapify(queue)
    while queue:
        d,y,x=heapq.heappop(queue)
        if d!=distance[y,x]:continue
        for a,b in ((1,0),(-1,0),(0,1),(0,-1)):
            yy,xx=y+a,x+b
            if not (0<=yy<g['height'] and 0<=xx<g['width'] and sea[yy,xx]):continue
            step=g['dy']*111.2 if a else g['dx']*111.2*math.cos(math.radians(g['north']-(y+.5)*g['dy']))
            nd=d+step
            if nd<=buffer_km and nd<distance[yy,xx]:distance[yy,xx]=nd;heapq.heappush(queue,(nd,yy,xx))
    bands=[]
    for i in range(3):
        with rasterio.open('/tmp/whale-depth-'+str(i)+'.tif') as src:bands.append(src.read(1))
    raw=np.concatenate(bands,axis=1)
    depth=-raw.reshape(g['height'],2,g['width'],2).mean(axis=(1,3))
    cells=[]
    for y,x in zip(*np.where(np.isfinite(distance))):
        outer=any(not (0<=y+a<g['height'] and 0<=x+b<g['width']) or (sea[y+a,x+b] and not np.isfinite(distance[y+a,x+b])) for a,b in ((1,0),(-1,0),(0,1),(0,-1)))
        cells.append([int(y),int(x),round(float(depth[y,x]),1),round(float(distance[y,x]),3),int((y,x) in local),int(outer)])
    output={k:g[k] for k in ('north','west','dy','dx','height','width')}
    output.update(bufferKm=buffer_km,source='EMODnet bathymetry; water-connected buffer around unchanged sailing range',cellColumns=['row','col','depthM','distanceToTourKm','insideTour','outerBoundary'],cells=cells)
    with gzip.open('data/herring_grid.bin','wt') as f:json.dump(output,f,separators=(',',':'))
    outside=[c for c in cells if not c[4]]
    env=make_grid(4,outside)
    with gzip.open('data/herring_environment_grid.bin','wt') as f:json.dump(env,f,separators=(',',':'))
    print({'localCells':len(local),'movementCells':len(cells),'outsideCells':len(outside),'bufferKm':buffer_km,'outsideForcingShape':[env['height'],env['width']]})

if __name__=='__main__':build()
