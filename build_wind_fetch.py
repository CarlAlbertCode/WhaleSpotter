"""Precompute the unchanged 16 shoreline-fetch rays for the bundled sea grid."""
import math, gzip, json, base64
import numpy as np
import habitat,wave_physics

g=habitat.grid();cells=np.asarray(g['cells']);rows=cells[:,0];cols=cells[:,1]
wet=np.unpackbits(np.frombuffer(base64.b64decode(g['seaMask']),dtype=np.uint8))[:g['width']*g['height']]
values=np.zeros((len(cells),16),dtype=np.uint8)
for sector in range(16):
    angle=math.radians(sector*22.5);alive=np.arange(len(cells))
    for step in range(1,101):
        distance=step*.45
        y=np.rint(rows[alive]+math.cos(angle)*distance/(g['dy']*111.2)).astype(int)
        x=np.rint(cols[alive]-math.sin(angle)*distance/(g['dx']*38)).astype(int)
        inside=(y>=0)&(y<g['height'])&(x>=0)&(x<g['width'])
        alive=alive[inside];y=y[inside];x=x[inside]
        water=wet[y*g['width']+x].astype(bool)
        values[alive[~water],sector]=step
        alive=alive[water]
        if not len(alive):break
with gzip.open(habitat.DATA/'wind_fetch.bin','wb',compresslevel=9) as f:
    f.write((json.dumps({'grid':wave_physics.fetch_grid_signature(g)},separators=(',',':'))+'\n').encode())
    f.write(values.tobytes())
print('Precomputed shoreline rays:',len(cells)*16,'bytes:',(habitat.DATA/'wind_fetch.bin').stat().st_size)
