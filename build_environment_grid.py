"""Desktop build of the fixed NorKyst-to-sea-grid mapping. No provider calls."""
import gzip,json,math
from pathlib import Path
from rasterio.warp import transform
import habitat
CRS='+proj=stere +lat_0=90 +lat_ts=60 +lon_0=70 +x_0=3369600 +y_0=1844800 +a=6378137 +b=6356752.3142 +units=m +no_defs'
def make_grid(stride,cells=None):
    cells=habitat.grid()['cells'] if cells is None else cells;coords=[habitat.coordinate(c) for c in cells]
    xs,ys=transform('EPSG:4326',CRS,[p[1] for p in coords],[p[0] for p in coords])
    spacing=800*stride
    x0=math.floor(min(xs)/spacing)*stride-stride;x1=math.ceil(max(xs)/spacing)*stride+stride
    y0=math.floor(min(ys)/spacing)*stride-stride;y1=math.ceil(max(ys)/spacing)*stride+stride
    width=(x1-x0)//stride+1;height=(y1-y0)//stride+1
    px=[800*(x0+stride*x) for y in range(height) for x in range(width)]
    py=[800*(y0+stride*y) for y in range(height) for x in range(width)]
    lon,lat=transform(CRS,'EPSG:4326',px,py)
    mapping=[[c[0],c[1],round((y/800-y0)/stride),round((x/800-x0)/stride)] for c,x,y in zip(cells,xs,ys)]
    output={'source':'MET Norway NorKyst v3 member 00','projection':CRS,'nativeResolutionM':800,
            'sampleSpacingM':spacing,'x0':x0,'x1':x1,'y0':y0,'y1':y1,'stride':stride,
            'width':width,'height':height,'coordinates':[[round(a,5),round(b,5)] for a,b in zip(lat,lon)],'mapping':mapping}
    return output

def build():
    output=make_grid(2)
    output['native']=make_grid(1)
    with gzip.open('data/environment_grid.bin','wt') as f:json.dump(output,f,separators=(',',':'))
    print({'nativeShape':[output['native']['height'],output['native']['width']],'mappedSeaCells':len(output['mapping']),'legacyCacheCompatible':True})
if __name__=='__main__':build()
