self.window=self;
importScripts('/map-core.js');
let data,lookup,samples;
self.onmessage=({data:job})=>{
  try{
    const {grid:g,stats,tour,best,id}=job, factor=2;
    if(job.cells){
      data=new Float64Array(job.cells);lookup=new Map();
      for(let i=0;i<data.length;i+=3)lookup.set(data[i]*g.width+data[i+1],[data[i],data[i+1],data[i+2]]);
      samples=new Float64Array(data.length/3*4);
      for(let i=0;i<data.length;i+=3)for(let y=0;y<2;y++)for(let x=0;x<2;x++)
        samples[i/3*4+y*2+x]=WhaleHeatSample(lookup,g,data[i],data[i+1],(y+.5)/2,(x+.5)/2);
    }
    const pixels=new Uint8ClampedArray(g.width*g.height*16),mask=new Uint8Array(g.width*g.height),drawn=[],lines=[];
    const palette=self.WhaleHeatPalette;
    for(let n=0;n<data.length;n+=3){
      const y=data[n],x=data[n+1],score=data[n+2],key=y*g.width+x;mask[key]=1;
      if(best&&(stats.flat||score<=stats.min||score<stats.cutoff))continue;
      for(let yy=0;yy<factor;yy++)for(let xx=0;xx<factor;xx++){
        const value=samples[n/3*4+yy*2+xx],bin=Math.max(0,Math.min(1000,Math.round(value*10)));
        const level=tour?(stats.flat?.22:(stats.lower[bin]+stats.counts[bin]/2)/stats.count):Math.max(0,Math.min(1,value/100));
        const v=Math.min(3.999,4*level),lo=Math.floor(v),f=v-lo,i=((y*factor+yy)*g.width*factor+x*factor+xx)*4;
        for(let k=0;k<3;k++)pixels[i+k]=Math.round(palette[lo][k]*(1-f)+palette[lo+1][k]*f);
        pixels[i+3]=Math.round(tour?18+207*level**1.7:155+55*level);
      }
      drawn.push(key);
      if(tour&&!stats.flat&&score>stats.min&&score>=stats.outline)mask[key]=2;
    }
    if(tour){
      const core=new Uint8Array(mask.length);
      for(let n=0;n<data.length;n+=3){const y=data[n],x=data[n+1],i=y*g.width+x;if(mask[i]!==2)continue;let neighbors=0;
        for(let dy=-1;dy<=1;dy++)for(let dx=-1;dx<=1;dx++)if(y+dy>=0&&y+dy<g.height&&x+dx>=0&&x+dx<g.width&&mask[(y+dy)*g.width+x+dx]===2)neighbors++;
        if(neighbors>=5)core[i]=1;
      }
      for(let n=0;n<data.length;n+=3){const y=data[n],x=data[n+1],i=y*g.width+x;if(!core[i])continue;
        if(y>0&&mask[i-g.width]&&!core[i-g.width])lines.push(x,y,x+1,y);
        if(y<g.height-1&&mask[i+g.width]&&!core[i+g.width])lines.push(x,y+1,x+1,y+1);
        if(x>0&&mask[i-1]&&!core[i-1])lines.push(x,y,x,y+1);
        if(x<g.width-1&&mask[i+1]&&!core[i+1])lines.push(x+1,y,x+1,y+1);
      }
    }
    const keys=new Uint32Array(drawn),outline=new Float32Array(lines);
    self.postMessage({id,pixels,keys,outline},[pixels.buffer,keys.buffer,outline.buffer]);
  }catch(e){self.postMessage({id:job.id,error:String(e)})}
};
