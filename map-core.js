(() => {
  'use strict';
  const TILE = 256;
  const MIN_ZOOM = 5;
  const MAX_ZOOM = 14;
  const WORLD_LAT = 85.05112878;
  const clamp = (x, min, max) => Math.max(min, Math.min(max, x));
  const escapeText = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

  function heatDistribution(cells) {
    const counts=new Uint32Array(1001);let count=0,min=1000,max=0;
    for(const p of cells){if(!Number.isFinite(p[2]))continue;const b=clamp(Math.round(p[2]*10),0,1000);counts[b]++;count++;min=Math.min(min,b);max=Math.max(max,b)}
    const lower=new Uint32Array(1001);let sum=0;
    for(let b=0;b<=1000;b++){lower[b]=sum;sum+=counts[b]}
    const quantile=q=>{for(let b=0;b<=1000;b++)if(lower[b]+counts[b]>=Math.max(1,count*q))return b;return 0};
    return {counts,lower,count,min:count?min/10:0,max:count?max/10:0,flat:!count||min===max,
      close:quantile(.95)-quantile(.1)<50,cutoff:quantile(.9)/10,outline:quantile(.95)/10,
      rank(score){const b=clamp(Math.round(score*10),0,1000);return count?(lower[b]+counts[b]/2)/count:0},
      strongerThan(score){return count?Math.floor(100*lower[clamp(Math.round(score*10),0,1000)]/count):0}};
  }

  function project(lat, lon, zoom) {
    const scale = TILE * 2 ** zoom;
    const latitude = clamp(lat, -WORLD_LAT, WORLD_LAT) * Math.PI / 180;
    return {
      x: (lon + 180) / 360 * scale,
      y: (0.5 - Math.log(Math.tan(Math.PI / 4 + latitude / 2)) / (2 * Math.PI)) * scale
    };
  }
  function unproject(x, y, zoom) {
    const scale = TILE * 2 ** zoom;
    return {lat: Math.atan(Math.sinh(Math.PI * (1 - 2 * y / scale))) * 180 / Math.PI,
      lon: x / scale * 360 - 180};
  }

  function heatSample(lookup,g,y,x,fy=.5,fx=.5,ledger=false){
    const center=lookup.get(y*g.width+x);if(!center)return null;
    const sy=fy<.5?-1:1,sx=fx<.5?-1:1,wy=Math.abs(fy-.5),wx=Math.abs(fx-.5);
    const neighbor=(a,b)=>a>=0&&a<g.height&&b>=0&&b<g.width?lookup.get(a*g.width+b):null;
    const horizontal=neighbor(y,x+sx),vertical=neighbor(y+sy,x);
    const diagonal=horizontal&&vertical?neighbor(y+sy,x+sx):null;
    const parts=[[center,(1-wy)*(1-wx)],[horizontal,(1-wy)*wx],[vertical,wy*(1-wx)],[diagonal,wy*wx]].filter(p=>p[0]&&p[1]>0);
    const total=parts.reduce((n,p)=>n+p[1],0);
    if(!ledger)return parts.reduce((n,p)=>n+p[0][2]*p[1],0)/total;
    const result=center.slice();
    for(let j=3;j<Math.min(10,center.length);j++)result[j]=parts.reduce((n,p)=>n+p[0][j]*p[1],0)/total;
    if(center.length>22)result[22]=parts.reduce((n,p)=>n+(p[0][22]||0)*p[1],0)/total;
    if(center.length>19)result[19]=parts.reduce((n,p)=>n+(p[0][19]||0)*p[1],0)/total;
    result[2]=center.length>=10?result.slice(3,10).reduce((a,b)=>a+b,0)+(result[19]||0):parts.reduce((n,p)=>n+p[0][2]*p[1],0)/total;
    return result;
  }
  window.WhaleHeatSample=heatSample;

  class WhaleMap {
    constructor(host, options = {}) {
      if (!host) throw new Error('Map container missing');
      this.host = host;
      this.center = options.center || [70.05, 21.5];
      this.zoom = options.zoom || 9;
      this.bearing = 0;
      this.following = null;
      this.bounds = options.bounds || [[-85,-180],[85,180]];
      this.layers = new Map();
      this.visible = new Map();
      this.cache = new Map();
      this.tiles = new window.WhaleTileLoader();
      this.depthCache = new Map();

      this.depthEnabled = false;
      this.hits = [];
      this.onClick = options.onClick || null;
      this.requestTile = options.tileUrl || ((z,x,y) => `/map/tiles/${z}/${x}/${y}.png`);
      this.requestDepth = options.depthUrl || ((z,x,y) => `/map/depth/${z}/${x}/${y}.png`);
      this.target = document.createElement('div');
      this.target.className = 'whalemap';
      this.target.innerHTML = '<canvas class="whalemap-tiles"></canvas><canvas class="whalemap-features"></canvas>' +
        '<div class="whalemap-controls"><button type="button" aria-label="Zoom in">+</button><button type="button" aria-label="Zoom out">−</button><button type="button" class="whalemap-north" aria-label="Reset north"><span aria-hidden="true">↑</span><small>N</small></button></div><button type="button" class="whalemap-follow" hidden></button>' +
        '<div class="whalemap-status" role="status"></div><div class="whalemap-popup" hidden></div><div class="whalemap-scale"><span></span><i></i></div>' +
        '<div class="whalemap-attrib">© <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">OpenStreetMap contributors</a> · Not for navigation</div>';
      this.host.append(this.target);
      this.tileCanvas = this.target.querySelector('.whalemap-tiles');
      this.featureCanvas = this.target.querySelector('.whalemap-features');
      this.tileCtx = this.tileCanvas.getContext('2d');
      this.featureCtx = this.featureCanvas.getContext('2d');
      this.popup = this.target.querySelector('.whalemap-popup');
      this.status = this.target.querySelector('.whalemap-status');
      this.attrib = this.target.querySelector('.whalemap-attrib');
      this.scale = this.target.querySelector('.whalemap-scale');
      this.reportTail = new Path2D('M54,57 C44,40 34,42 25,33 C26,47 32,56 46,58 C49,63 49,68 47,72 C52,70 56,70 61,72 C59,66 60,61 63,58 C77,56 82,46 83,33 C73,41 64,40 54,57 Z');
      const [inButton, outButton] = this.target.querySelectorAll('.whalemap-controls button');
      if(window.WhaleIcons){inButton.innerHTML=window.WhaleIcons.svg('plus');outButton.innerHTML=window.WhaleIcons.svg('minus')}
      inButton.addEventListener('click', () => this.setView(this.center, this.zoom + 1));
      outButton.addEventListener('click', () => this.setView(this.center, this.zoom - 1));
      this.northButton=this.target.querySelector('.whalemap-north');
      if(window.WhaleIcons)this.northButton.querySelector('span').innerHTML=window.WhaleIcons.svg('compass');
      this.followButton=this.target.querySelector('.whalemap-follow');
      this.northButton.onclick=()=>{this.stopFollowing();this.setBearing(0)};
      this.followButton.onclick=()=>this.stopFollowing();
      this.attachEvents();
      this.observer = new ResizeObserver(() => this.resize());
      this.observer.observe(this.host);
      this.resize();
    }

    resize() {
      const rect = this.host.getBoundingClientRect();
      this.width = Math.max(1, rect.width);
      this.height = Math.max(1, rect.height);
      this.dpr = Math.min(2, window.devicePixelRatio || 1);
      for (const canvas of [this.tileCanvas, this.featureCanvas]) {
        canvas.width = Math.round(this.width * this.dpr);
        canvas.height = Math.round(this.height * this.dpr);
        canvas.style.width = `${this.width}px`;
        canvas.style.height = `${this.height}px`;
      }
      this.tileCtx.setTransform(this.dpr,0,0,this.dpr,0,0);
      this.featureCtx.setTransform(this.dpr,0,0,this.dpr,0,0);
      this.render();
    }
    flatScreen(lat, lon) {
      const center=project(this.center[0],this.center[1],this.zoom),p=project(lat,lon,this.zoom);
      return {x:this.width/2+p.x-center.x,y:this.height/2+p.y-center.y};
    }
    worldOffset(x,y){
      const r=this.bearing*Math.PI/180,c=Math.cos(r),s=Math.sin(r);
      return {x:x*c-y*s,y:x*s+y*c};
    }
    toScreen(lat, lon) {
      const p=this.flatScreen(lat,lon),x=p.x-this.width/2,y=p.y-this.height/2;
      const r=this.bearing*Math.PI/180,c=Math.cos(r),s=Math.sin(r);
      return {x:this.width/2+x*c+y*s,y:this.height/2-x*s+y*c};
    }
    toGeo(x,y){
      const c=project(this.center[0],this.center[1],this.zoom),d=this.worldOffset(x-this.width/2,y-this.height/2);
      return unproject(c.x+d.x,c.y+d.y,this.zoom);
    }
    placeAt(coord,point){
      const p=project(coord.lat,coord.lon,this.zoom),d=this.worldOffset(point.x-this.width/2,point.y-this.height/2);
      const c=unproject(p.x-d.x,p.y-d.y,this.zoom);this.center=[c.lat,c.lon];
    }
    setBearing(degrees){
      if(!Number.isFinite(degrees))return;
      this.bearing=((degrees%360)+360)%360;this.popup.hidden=true;this.render();
    }
    rotateBy(degrees){this.stopFollowing();this.setBearing(this.bearing+degrees)}
    boatBearing(v){
      const course=Number.isFinite(v.course)&&v.course>=0&&v.course<360?v.course:null;
      const heading=Number.isFinite(v.heading)&&v.heading>=0&&v.heading<360?v.heading:null;
      return v.speed>.5&&course!==null?course:heading;
    }
    followBoat(v){
      const direction=this.boatBearing(v),age=Date.now()-Date.parse(v.ts);
      if(direction===null||!Number.isFinite(age)||age< -60000||age>=120000)return false;
      const isNew=this.following!==String(v.mmsi);
      this.following=String(v.mmsi);this.followName=v.name||String(v.mmsi);
      if(!isNew&&this.center[0]===v.lat&&this.center[1]===v.lon&&this.bearing===direction)return true;
      const keepPopup=!isNew&&!this.popup.hidden;
      this.bearing=direction;this.setView([v.lat,v.lon],isNew?Math.max(this.zoom,10):this.zoom);
      if(keepPopup)this.popup.hidden=false;
      this.updateCompass();return true;
    }
    syncFollowing(vessels,available=true){
      if(!this.following)return;
      const v=vessels.find(v=>String(v.mmsi)===this.following);
      if(!available||!v||!this.followBoat(v)){
        this.stopFollowing();
        this.host.dispatchEvent(new CustomEvent('followpaused'));
      }
    }
    stopFollowing(){this.following=null;this.updateCompass()}
    updateCompass(){
      if(!this.northButton)return;
      const no=window.WSLanguage?.get()==='no';
      this.northButton.querySelector('span').style.transform=`rotate(${-this.bearing}deg)`;
      this.northButton.querySelector('small').textContent=Math.round(this.bearing)%360===0?'N':'N '+Math.round(this.bearing)%360+'°';
      this.northButton.setAttribute('aria-label',(no?'Nord opp':'North up')+' · '+Math.round(this.bearing)+'°');
      this.northButton.title=no?'Trykk for nord opp':'Tap for north up';
      this.followButton.hidden=!this.following;
      this.followButton.textContent=(no?'Følger ':'Following ')+(this.followName||'')+' · AIS ×';
      this.followButton.title=no?'Stopp følging':'Stop following';
      this.followButton.setAttribute('aria-label',this.followButton.title+' · '+(this.followName||''));
    }
    requestRender(){if(this.renderFrame)return;this.renderFrame=requestAnimationFrame(()=>{this.renderFrame=null;this.render()})}
    setView(coords, zoom = this.zoom) {
      if (!Array.isArray(coords) || !coords.every(Number.isFinite)) return;
      this.zoom = clamp(Math.round(zoom), MIN_ZOOM, MAX_ZOOM);
      const [[minLat,minLon],[maxLat,maxLon]] = this.bounds;
      this.center = [clamp(coords[0], minLat, maxLat), clamp(coords[1], minLon, maxLon)];
      this.popup.hidden = true;
      this.render();
    }
    zoomAt(point, zoom) {
      const before = this.toGeo(point.x, point.y);
      const next = clamp(Math.round(zoom), MIN_ZOOM, MAX_ZOOM);
      if (next === this.zoom) return;
      this.zoom=next;this.placeAt(before,point);this.popup.hidden=true;this.render();
    }
    fitBounds(points, maxZoom = 11) {
      if (!points.length) return;
      const minLat = Math.min(...points.map(p=>p[0]));
      const maxLat = Math.max(...points.map(p=>p[0]));
      const minLon = Math.min(...points.map(p=>p[1]));
      const maxLon = Math.max(...points.map(p=>p[1]));
      const center = [(minLat+maxLat)/2,(minLon+maxLon)/2];
      for (let z = Math.min(maxZoom, MAX_ZOOM);z >= MIN_ZOOM;z--) {
        const a=project(minLat,minLon,z),b=project(maxLat,maxLon,z);
        if (Math.abs(b.x-a.x) < this.width - 90 && Math.abs(b.y-a.y) < this.height - 90) {
          this.setView(center,z);return;
        }
      }
      this.setView(center,MIN_ZOOM);
    }
    queueFeatures(){if(this.featureFrame)return;this.featureFrame=requestAnimationFrame(()=>{this.featureFrame=null;this.drawFeatures()})}
    setData(key, data) {
      this.layers.set(key, data || []);
      if(this.popupId&&!this.popup.hidden){
        const latest=(data||[]).find(v=>v.id===this.popupId);
        if(latest)this.updatePopupContent(latest);
      }
      this.queueFeatures();
    }
    setVisible(key, value) { this.visible.set(key, Boolean(value)); this.queueFeatures(); }
    setHeatmap(data,bestOnly=false,mode='tour'){
      if(this.heatData===data&&this.heatBest===bestOnly&&this.heatMode===mode)return;
      this.heatData=data;this.heatBest=bestOnly;this.heatMode=mode;
      this.heatLookup=new Map();
      if(!data){this.heatCanvas=null;this.heatStats=null;this.queueFeatures();return}
      for(const cell of data.cells)this.heatLookup.set(cell[0]*data.grid.width+cell[1],cell);
      this.rebuildHeatmap();
    }
    heatViewKey(){return [this.center[0].toFixed(5),this.center[1].toFixed(5),this.zoom,this.bearing.toFixed(1),this.width,this.height].join(':')}
    scheduleHeatmap(){
      if(!this.heatData||this.heatMode!=='tour'||!this.width||this.heatView===this.heatViewKey())return;
      clearTimeout(this.heatTimer);this.heatTimer=setTimeout(()=>this.rebuildHeatmap(),300);
    }
    rebuildHeatmap(){
      clearTimeout(this.heatTimer);
      if(!this.heatData)return;
      const data=this.heatData,g=data.grid,tour=this.heatMode==='tour';
      this.heatView=this.heatViewKey();
      let sample=data.cells;
      if(tour){
        const corners=[[0,0],[this.width,0],[this.width,this.height],[0,this.height]].map(p=>this.toGeo(...p));
        const minY=Math.floor((g.north-Math.max(...corners.map(c=>c.lat)))/g.dy),maxY=Math.floor((g.north-Math.min(...corners.map(c=>c.lat)))/g.dy);
        const minX=Math.floor((Math.min(...corners.map(c=>c.lon))-g.west)/g.dx),maxX=Math.floor((Math.max(...corners.map(c=>c.lon))-g.west)/g.dx);
        sample=data.cells.filter(c=>{
          if(c[0]<minY||c[0]>maxY||c[1]<minX||c[1]>maxX)return false;
          const p=this.toScreen(g.north-(c[0]+.5)*g.dy,g.west+(c[1]+.5)*g.dx);
          return p.x>=0&&p.y>=0&&p.x<this.width&&p.y<this.height;
        });
      }
      this.heatLocal=tour&&sample.length>=16;
      const stats=heatDistribution(this.heatLocal?sample:data.cells);
      if(typeof Worker!=='undefined'&&!this.heatWorkerFailed){
        this.heatPending={id:(this.heatJobId=(this.heatJobId||0)+1),data,stats,tour,best:this.heatBest,local:this.heatLocal};
        this.startHeatWorker();return;
      }
      this.heatStats=stats;
      const factor=this.heatRasterScale=2,c=document.createElement('canvas');c.width=g.width*factor;c.height=g.height*factor;
      const ctx=c.getContext('2d'),pixels=ctx.createImageData(c.width,c.height),mask=new Uint8Array(g.width*g.height);
      const palette=window.WhaleHeatPalette;
      this.heatDrawn=new Set();
      for(const cell of data.cells){
        const [y,x,score]=cell,key=y*g.width+x;mask[key]=1;
        const best=!stats.flat&&score>stats.min&&score>=stats.cutoff;
        if(this.heatBest&&!best)continue;
        for(let yy=0;yy<factor;yy++)for(let xx=0;xx<factor;xx++){
          const value=heatSample(this.heatLookup,g,y,x,(yy+.5)/factor,(xx+.5)/factor);
          const level=tour?(stats.flat?.22:stats.rank(value)):clamp(value/100,0,1);
          const n=Math.min(3.999,4*level),lo=Math.floor(n),f=n-lo,i=((y*factor+yy)*c.width+x*factor+xx)*4;
          for(let k=0;k<3;k++)pixels.data[i+k]=Math.round(palette[lo][k]*(1-f)+palette[lo+1][k]*f);
          pixels.data[i+3]=Math.round(tour?18+207*level**1.7:155+55*level);
        }
        this.heatDrawn.add(key);
        if(tour&&!stats.flat&&score>stats.min&&score>=stats.outline)mask[key]=2;
      }
      ctx.putImageData(pixels,0,0);ctx.scale(factor,factor);
      if(tour){
        const core=new Uint8Array(mask.length);
        for(const [y,x] of data.cells){const i=y*g.width+x;if(mask[i]!==2)continue;let neighbors=0;
          for(let dy=-1;dy<=1;dy++)for(let dx=-1;dx<=1;dx++)if(y+dy>=0&&y+dy<g.height&&x+dx>=0&&x+dx<g.width&&mask[(y+dy)*g.width+x+dx]===2)neighbors++;
          if(neighbors>=5)core[i]=1;
        }
        ctx.beginPath();ctx.strokeStyle='rgba(255,250,219,.85)';ctx.lineWidth=.6;
        for(const [y,x] of data.cells){const i=y*g.width+x;if(!core[i])continue;
          if(y>0&&mask[i-g.width]&&!core[i-g.width]){ctx.moveTo(x,y);ctx.lineTo(x+1,y)}
          if(y<g.height-1&&mask[i+g.width]&&!core[i+g.width]){ctx.moveTo(x,y+1);ctx.lineTo(x+1,y+1)}
          if(x>0&&mask[i-1]&&!core[i-1]){ctx.moveTo(x,y);ctx.lineTo(x,y+1)}
          if(x<g.width-1&&mask[i+1]&&!core[i+1]){ctx.moveTo(x+1,y);ctx.lineTo(x+1,y+1)}
        }
        ctx.stroke();
      }
      this.heatCanvas=c;this.queueFeatures();this.host.dispatchEvent(new CustomEvent('heatscalechange'));
    }
    startHeatWorker(){
      if(this.heatWorkerBusy||!this.heatPending)return;
      if(!this.heatWorker){
        try{this.heatWorker=new Worker('/heat-worker.js')}
        catch(_){this.heatWorkerFailed=true;this.rebuildHeatmap();return}
        this.heatWorker.onmessage=({data:result})=>{
          this.heatWorkerBusy=false;
          if(result.error){this.heatWorker.onerror();return}
          const job=this.heatRunning;
          if(result.id===this.heatJobId&&job.data===this.heatData){
            const g=job.data.grid,c=document.createElement('canvas');c.width=g.width*2;c.height=g.height*2;
            const ctx=c.getContext('2d');ctx.putImageData(new ImageData(result.pixels,c.width,c.height),0,0);ctx.scale(2,2);
            ctx.beginPath();ctx.strokeStyle='rgba(255,250,219,.85)';ctx.lineWidth=.6;
            for(let i=0;i<result.outline.length;i+=4){ctx.moveTo(result.outline[i],result.outline[i+1]);ctx.lineTo(result.outline[i+2],result.outline[i+3])}
            ctx.stroke();this.heatRasterScale=2;this.heatCanvas=c;this.heatDrawn=new Set(result.keys);
            this.heatStats=job.stats;this.heatLocal=job.local;this.heatPainting=false;
            this.queueFeatures();this.host.dispatchEvent(new CustomEvent('heatscalechange'));
            this.host.dispatchEvent(new CustomEvent('heatpaintend'));
          }
          this.heatRunning=null;this.startHeatWorker();
        };
        this.heatWorker.onerror=()=>{this.heatWorker.terminate();this.heatWorker=null;this.heatWorkerFailed=true;this.heatWorkerBusy=false;this.heatPainting=false;this.heatRunning=null;this.heatPending=null;this.rebuildHeatmap();this.host.dispatchEvent(new CustomEvent('heatpaintend'))};
      }
      const job=this.heatRunning=this.heatPending;this.heatPending=null;this.heatWorkerBusy=true;this.heatPainting=true;
      const {rank,strongerThan,...stats}=job.stats,message={id:job.id,grid:job.data.grid,stats,tour:job.tour,best:job.best};
      if(this.heatWorkerData!==job.data){
        const values=new Float64Array(job.data.cells.length*3);
        for(let i=0;i<job.data.cells.length;i++){const c=job.data.cells[i];values.set([c[0],c[1],c[2]],i*3)}
        message.cells=values.buffer;this.heatWorkerData=job.data;
      }
      this.heatWorker.postMessage(message,message.cells?[message.cells]:[]);
    }
    heatHit(coord){
      if(!this.heatData||this.heatPainting||this.visible.get('heatmap')===false)return null;
      const g=this.heatData.grid,y=Math.floor((g.north-coord.lat)/g.dy),x=Math.floor((coord.lon-g.west)/g.dx);
      if(y<0||y>=g.height||x<0||x>=g.width)return null;
      const key=y*g.width+x,cell=this.heatLookup.get(key);if(!cell||!this.heatDrawn?.has(key))return null;
      return {heatCell:heatSample(this.heatLookup,g,y,x,(g.north-coord.lat)/g.dy-y,(coord.lon-g.west)/g.dx-x,true)};
    }

    setBathymetry(enabled) {
      this.depthEnabled = Boolean(enabled);
      const norwegian = window.WSLanguage?.get() === 'no';
      const [zoomIn, zoomOut] = this.target.querySelectorAll('.whalemap-controls button');
      zoomIn.setAttribute('aria-label', norwegian ? 'Zoom inn' : 'Zoom in');
      zoomOut.setAttribute('aria-label', norwegian ? 'Zoom ut' : 'Zoom out');
      this.attrib.innerHTML = '© <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">' + (norwegian ? 'OpenStreetMap-bidragsytere' : 'OpenStreetMap contributors') + '</a>' +
        (enabled ? ' · EMODnet ' + (norwegian ? 'dybde' : 'depth') : '') + ' · ' + (norwegian ? 'Ikke til navigasjon' : 'Not for navigation');
      this.updateCompass();this.drawTiles();
    }
    updatePopupContent(hit) {
      const content=this.popup.querySelector('.whalemap-popup-body');
      const html=typeof hit.popup==='function'?hit.popup():hit.popup;
      if(content&&content.innerHTML!==html){
        const open=[...(content.querySelectorAll?.('details')||[])].map(d=>d.open),scroll=this.popup.scrollTop;
        content.innerHTML=html;
        [...(content.querySelectorAll?.('details')||[])].forEach((d,i)=>{d.open=!!open[i]});
        this.popup.scrollTop=scroll;
      }
      const actions=hit.actions||[],buttons=[...this.popup.querySelectorAll('.vessel-action')];
      for(let i=0;i<Math.max(actions.length,buttons.length);i++){
        if(!actions[i]){buttons[i]?.remove();continue;}
        const button=buttons[i]||document.createElement('button');
        button.type='button';button.className='button primary vessel-action';button.textContent=actions[i].label;
        button.onclick=()=>{actions[i].run();this.popup.hidden=true};
        if(!buttons[i])this.popup.append(button);
      }
      this.updateNearbyBoats(hit);
    }
    nearbyVessels(hit){
      if(!hit.id?.startsWith('ais:'))return [];
      const point=Number.isFinite(hit.lat)?this.toScreen(hit.lat,hit.lon):hit;
      return [hit,...this.hits.filter(h=>h.id?.startsWith('ais:')&&h.id!==hit.id&&Math.hypot(h.x-point.x,h.y-point.y)<28)];
    }
    updateNearbyBoats(hit){
      const nearby=this.nearbyVessels(hit);let field=this.popup.querySelector('.nearby-boats');
      if(nearby.length<2){field?.remove();return}
      if(!field){field=document.createElement('label');field.className='nearby-boats';field.innerHTML='<span></span><select class="field"></select>';this.popup.append(field)}
      field.querySelector('span').textContent=window.WSLanguage.t('boatsHere',{count:nearby.length});
      const select=field.querySelector('select'),key=JSON.stringify(nearby.map(v=>[v.id,v.label]));
      if(select.dataset.key!==key){
        select.replaceChildren(...nearby.map(v=>{const option=document.createElement('option');option.value=v.id;option.textContent=(v.label||v.id.slice(4))+' · '+v.id.slice(4);return option}));select.dataset.key=key;
      }
      select.value=hit.id;
      select.onchange=()=>{const vessel=(this.layers.get('whale')||[]).find(v=>v.id===select.value);if(vessel){vessel.onSelect?.();this.showPopup(vessel,this.toScreen(vessel.lat,vessel.lon))}};
    }
    showPopup(hit, screen) {
      this.popupId=hit.id||null;
      this.popup.innerHTML='<button class="whalemap-close" type="button" aria-label="'+(window.WSLanguage?.get()==='no'?'Lukk båtdetaljer':'Close details')+'">'+(window.WhaleIcons?.svg('close')||'×')+'</button><div class="whalemap-popup-body"></div>';
      this.updatePopupContent(hit);
      this.popup.hidden=false;
      this.popup.querySelector('.whalemap-close').onclick=()=>{this.popup.hidden=true;this.queueFeatures()};
      this.popup.style.left=`${clamp(screen.x,15,Math.max(15,this.width-340))}px`;
      this.popup.style.top=`${clamp(screen.y-15,60,Math.max(60,this.height-250))}px`;
      this.queueFeatures();
    }
    attachEvents() {
      const c = this.featureCanvas;
      const pointers = new Map();
      let dragging = null, pinch = null, suppressTap = false;
      const span = () => {
        const [a,b] = [...pointers.values()];
        return {distance:Math.hypot(a.x-b.x,a.y-b.y),angle:Math.atan2(b.y-a.y,b.x-a.x),midpoint:{x:(a.x+b.x)/2,y:(a.y+b.y)/2}};
      };
      c.addEventListener('pointerdown', e => {
        c.setPointerCapture(e.pointerId);
        pointers.set(e.pointerId,{x:e.clientX,y:e.clientY});
        if (pointers.size === 1) {
          dragging = {x:e.clientX,y:e.clientY,origin:this.center, moved:false};
          suppressTap = false;
        } else if (pointers.size === 2) {
          pinch = span();pinch.zoomDistance=pinch.distance;
          dragging = null;
          suppressTap = true;
        }
      });
      c.addEventListener('pointermove', e => {
        if (pointers.has(e.pointerId)) pointers.set(e.pointerId,{x:e.clientX,y:e.clientY});
        if (pinch && pointers.size >= 2) {
          const current=span(),rect=c.getBoundingClientRect();
          const anchor=this.toGeo(pinch.midpoint.x-rect.left,pinch.midpoint.y-rect.top);
          const delta=Math.atan2(Math.sin(current.angle-pinch.angle),Math.cos(current.angle-pinch.angle))*180/Math.PI;
          this.stopFollowing();this.bearing=(this.bearing-delta+360)%360;
          const ratio=current.distance/Math.max(1,pinch.zoomDistance);
          current.zoomDistance=pinch.zoomDistance;
          if(ratio>1.3||ratio<.77){this.zoom=clamp(this.zoom+(ratio>1?1:-1),MIN_ZOOM,MAX_ZOOM);current.zoomDistance=current.distance}
          this.placeAt(anchor,{x:current.midpoint.x-rect.left,y:current.midpoint.y-rect.top});
          pinch=current;this.popup.hidden=true;this.requestRender();
          return;
        }
        if (!dragging) {
          const p = this.pointer(e);
          c.style.cursor = this.hits.some(h => Math.hypot(h.x-p.x,h.y-p.y)<h.r+5)?'pointer':'grab';
          return;
        }
        const dx=e.clientX-dragging.x,dy=e.clientY-dragging.y;
        if (Math.hypot(dx,dy)>4) dragging.moved=true;
        if (!dragging.moved) return;
        const start = project(dragging.origin[0],dragging.origin[1],this.zoom);
        const delta=this.worldOffset(dx,dy),target=unproject(start.x-delta.x,start.y-delta.y,this.zoom);
        this.stopFollowing();this.center=[target.lat,target.lon];this.popup.hidden=true;this.requestRender();
      });
      c.addEventListener('pointerup', e => {
        pointers.delete(e.pointerId);
        if (pinch) {pinch = null;dragging = null;return;}
        if (!dragging) return;
        const moved = dragging.moved;
        dragging = null;
        if (moved || suppressTap) return;
        const p=this.pointer(e),coord=this.toGeo(p.x,p.y);
        const hit=this.pickHit(p)||this.heatHit(coord);
        if (this.onClick && this.onClick(coord,hit)===true) return;
        if (hit?.popup) this.showPopup(hit,p);
        if (hit?.onSelect) hit.onSelect();
      });
      c.addEventListener('pointercancel', e => {pointers.delete(e.pointerId);pinch=null;dragging=null;suppressTap=true});
      c.addEventListener('wheel', e => {e.preventDefault();if(e.shiftKey)this.rotateBy(e.deltaY<0?-10:10);else this.zoomAt(this.pointer(e),this.zoom+(e.deltaY<0?1:-1));},{passive:false});
      c.addEventListener('dblclick',e=>{e.preventDefault();this.zoomAt(this.pointer(e),this.zoom+1)});
    }
    pickHit(point) {
      let nearest=null,distance=Infinity;
      for(let i=this.hits.length-1;i>=0;i--){
        const hit=this.hits[i],d=Math.hypot(hit.x-point.x,hit.y-point.y);
        if(d<hit.r+5&&d<distance-.01){nearest=hit;distance=d;}
      }
      if(nearest)return nearest;
      return (this.labelHits||[]).find(h=>point.x>=h.left&&point.x<=h.right&&point.y>=h.top&&point.y<=h.bottom)?.hit||null;
    }
    pointer(e) { const r=this.featureCanvas.getBoundingClientRect();return {x:e.clientX-r.left,y:e.clientY-r.top}; }
    mapScale(){
      const metresPerPixel=Math.cos(this.center[0]*Math.PI/180)*2*Math.PI*6378137/(TILE*2**this.zoom);
      const limit=Math.min(96,Math.max(64,this.width*.25))*metresPerPixel;
      const unit=10**Math.floor(Math.log10(limit)),metres=[5,2,1].map(n=>n*unit).find(n=>n<=limit);
      return {metres,pixels:metres/metresPerPixel,label:metres>=1000?(metres/1000)+' km':metres+' m'};
    }
    updateScale(){
      if(!this.scale||!this.width)return;
      const value=this.mapScale();this.scale.querySelector('span').textContent=value.label;this.scale.querySelector('i').style.width=value.pixels+'px';
    }
    render() { this.updateCompass();this.updateScale();this.drawTiles();this.drawFeatures();this.scheduleHeatmap();clearTimeout(this.viewChangeTimer);this.viewChangeTimer=setTimeout(()=>this.host.dispatchEvent(new CustomEvent('viewchange')),100); }
    drawTiles() {
      if (!this.width) return;
      const ctx=this.tileCtx,w=this.width,h=this.height,z=this.zoom;
      ctx.clearRect(0,0,w,h);
      ctx.fillStyle='#102935';ctx.fillRect(0,0,w,h);
      const r=this.bearing*Math.PI/180,cos=Math.abs(Math.cos(r)),sin=Math.abs(Math.sin(r));
      const rx=cos*w/2+sin*h/2,ry=sin*w/2+cos*h/2;
      ctx.save();ctx.translate(w/2,h/2);ctx.rotate(-r);ctx.translate(-w/2,-h/2);
      const center=project(this.center[0],this.center[1],z);
      const left=center.x-w/2, top=center.y-h/2;
      let loaded=0,total=0;const wanted=[];
      const tx0=Math.floor((center.x-rx)/TILE),ty0=Math.floor((center.y-ry)/TILE);
      const tx1=Math.floor((center.x+rx)/TILE),ty1=Math.floor((center.y+ry)/TILE);
      for(let ty=ty0;ty<=ty1;ty++)for(let tx=tx0;tx<=tx1;tx++) {
        if(tx<0||ty<0||tx>=2**z||ty>=2**z)continue;
        const sx=Math.round(tx*TILE-left),sy=Math.round(ty*TILE-top);
        const id=`${z}/${tx}/${ty}`;total++;
        const image=this.cache.get(id);
        if (image) {
          ctx.save();ctx.filter='brightness(.66) saturate(.8) contrast(1.05)';
          ctx.drawImage(image,sx,sy,TILE+1,TILE+1);ctx.restore();loaded++;
        } else {
          ctx.fillStyle=(tx+ty)%2?'#142e3c':'#173342';ctx.fillRect(sx,sy,TILE,TILE);
          this.drawParentTile(ctx,z,tx,ty,sx,sy);
          wanted.push({key:'map:'+id,url:this.requestTile(z,tx,ty),priority:Math.hypot(sx+128-w/2,sy+128-h/2),done:img=>{this.rememberTile(this.cache,id,img,160);this.queueTiles()}});
        }
        if(this.depthEnabled){
          const depth=this.depthCache.get(id);
          if(depth){ctx.save();ctx.globalAlpha=.42;ctx.drawImage(depth,sx,sy,TILE+1,TILE+1);ctx.restore()}
          else wanted.push({key:'depth:'+id,url:this.requestDepth(z,tx,ty),priority:10000+Math.hypot(sx+128-w/2,sy+128-h/2),done:img=>{this.rememberTile(this.depthCache,id,img,48);this.queueTiles()}});
        }
      }
      ctx.restore();
      const connection=navigator.connection,slow=connection?.saveData||['slow-2g','2g'].includes(connection?.effectiveType);
      this.tiles.update(wanted,slow?1:3);
      const norwegian = window.WSLanguage?.get() === 'no';
      this.status.textContent=`${norwegian?'Kart':'Map'} ${loaded}/${total} ${norwegian?'kartbiter':'tiles'} · ${this.center[0].toFixed(3)}° N, ${this.center[1].toFixed(3)}° E · z${z}` +
        (loaded===0 && this.tiles.failures.size ? (norwegian ? ' · KARTBITER UTILGJENGELIGE' : ' · MAP TILES UNAVAILABLE') : '') + (this.depthEnabled ? (norwegian ? ' · dybde' : ' · depth') : '');
      this.status.classList.toggle('whalemap-error',loaded===0 && this.tiles.failures.size>0);
    }
    queueTiles(){if(this.tileFrame)return;this.tileFrame=requestAnimationFrame(()=>{this.tileFrame=null;this.drawTiles()})}
    rememberTile(cache,id,image,limit){cache.delete(id);cache.set(id,image);while(cache.size>limit)cache.delete(cache.keys().next().value)}
    drawParentTile(ctx,z,x,y,sx,sy){
      for(let level=z-1;level>=MIN_ZOOM;level--){
        const ratio=2**(z-level),image=this.cache.get(`${level}/${Math.floor(x/ratio)}/${Math.floor(y/ratio)}`);
        if(!image)continue;
        const size=TILE/ratio;ctx.save();ctx.filter='brightness(.66) saturate(.8) contrast(1.05)';
        ctx.drawImage(image,(x%ratio)*size,(y%ratio)*size,size,size,sx,sy,TILE+1,TILE+1);ctx.restore();return;
      }
    }
    drawHeatView(ctx){
      const key=this.heatViewKey()+':'+this.dpr;
      if(!this.heatViewport||this.heatViewportSource!==this.heatCanvas||this.heatViewportKey!==key){
        const view=this.heatViewport||document.createElement('canvas'),width=Math.round(this.width*this.dpr),height=Math.round(this.height*this.dpr);
        if(view.width!==width)view.width=width;if(view.height!==height)view.height=height;
        const target=view.getContext('2d');target.setTransform(this.dpr,0,0,this.dpr,0,0);target.clearRect(0,0,this.width,this.height);target.imageSmoothingEnabled=false;
        const g=this.heatData.grid;target.translate(this.width/2,this.height/2);target.rotate(-this.bearing*Math.PI/180);target.translate(-this.width/2,-this.height/2);
        for(let row=0;row<g.height;row+=4){
          const height=Math.min(4,g.height-row),a=this.flatScreen(g.north-row*g.dy,g.west),b=this.flatScreen(g.north-(row+height)*g.dy,g.west+g.width*g.dx);
          const factor=this.heatRasterScale||1;target.drawImage(this.heatCanvas,0,row*factor,g.width*factor,height*factor,a.x,a.y,b.x-a.x,b.y-a.y);
        }
        this.heatViewport=view;this.heatViewportSource=this.heatCanvas;this.heatViewportKey=key;
      }
      ctx.drawImage(this.heatViewport,0,0,this.width,this.height);
    }
    drawFeatures() {
      if (!this.width) return;
      const ctx=this.featureCtx;
      ctx.clearRect(0,0,this.width,this.height);
      this.hits=[];this.labelHits=[];
      if(this.heatCanvas&&this.visible.get('heatmap')!==false){
        this.drawHeatView(ctx);
      }
      const order=['gfw','history','priority','recent','track','fishing','candidate','whale','prey','sightings','forecastPoint'];
      for(const key of order){
        if(this.visible.get(key)===false)continue;
        const features=this.layers.get(key)||[];
        for(const feature of features){
          if(feature.type==='line'){
            ctx.strokeStyle=feature.color||'#e7d198';ctx.lineWidth=feature.width||3;
            ctx.beginPath();
            feature.points.forEach((pt,i)=>{const p=this.toScreen(pt[0],pt[1]);i?ctx.lineTo(p.x,p.y):ctx.moveTo(p.x,p.y)});
            ctx.stroke();continue;
          }
          const p=this.toScreen(feature.lat,feature.lon);
          if(p.x < -180||p.x > this.width+180||p.y < -180||p.y > this.height+180)continue;
          const color=feature.color||'#65d6cb';
          if(feature.type==='grid'){
            const d=(feature.step||.01)/2,corners=[[feature.lat-d,feature.lon-d],[feature.lat-d,feature.lon+d],[feature.lat+d,feature.lon+d],[feature.lat+d,feature.lon-d]].map(c=>this.toScreen(...c));
            ctx.beginPath();corners.forEach((c,i)=>i?ctx.lineTo(c.x,c.y):ctx.moveTo(c.x,c.y));ctx.closePath();ctx.fillStyle='rgba(151,77,186,.12)';ctx.strokeStyle='#8844a5';ctx.lineWidth=1.5;ctx.fill();ctx.stroke();
            this.hits.push({id:feature.id,x:p.x,y:p.y,r:Math.max(10,Math.min(24,Math.hypot(corners[0].x-p.x,corners[0].y-p.y))),popup:feature.popup});continue;
          }
          if(feature.type==='sighting'){
            ctx.save();ctx.translate(p.x,p.y);ctx.rotate(Math.PI/4);ctx.fillStyle='#174b5e';ctx.strokeStyle='#e5fbf6';ctx.lineWidth=2;ctx.fillRect(-10,-10,20,20);ctx.strokeRect(-10,-10,20,20);ctx.restore();
            ctx.save();ctx.translate(p.x-16.2,p.y-16.2);ctx.scale(.3,.3);ctx.fillStyle='#a7f0dd';ctx.fill(this.reportTail);ctx.restore();
            this.hits.push({id:feature.id,x:p.x,y:p.y,r:20,popup:feature.popup});continue;
          }
          if(feature.type==='zone'){
            const dist=feature.meters||1700;
            const other=this.toScreen(feature.lat+dist/111320,feature.lon);
            const r=clamp(Math.hypot(p.x-other.x,p.y-other.y),5,180);
            ctx.beginPath();ctx.setLineDash(feature.dashed?[5,6]:[]);ctx.lineWidth=2;
            ctx.strokeStyle=color;ctx.fillStyle=feature.fill||'rgba(87,194,195,.09)';
            ctx.arc(p.x,p.y,r,0,2*Math.PI);ctx.fill();ctx.stroke();ctx.setLineDash([]);
            if(feature.label){ctx.save();ctx.font='bold 13px system-ui';ctx.textAlign='center';ctx.textBaseline='middle';ctx.lineWidth=4;ctx.strokeStyle='#08202b';ctx.strokeText(feature.label,p.x,p.y);ctx.fillStyle='#ffffff';ctx.fillText(feature.label,p.x,p.y);ctx.restore();}
            this.hits.push({x:p.x,y:p.y,r:Math.max(12,Math.min(r,25)),popup:feature.popup,onSelect:feature.onSelect,actions:feature.actions});
          }else{
            const selected=!!feature.id&&(feature.id==='ais:'+this.following||(feature.id===this.popupId&&!this.popup.hidden));
            const vessel=feature.type==='vessel',size=selected?1.15:this.zoom<9?.68:this.zoom<11?.84:1;
            const radius=vessel?(feature.radius||6)*size:feature.radius||6;
            ctx.beginPath();
            if(feature.type==='vessel'&&Number.isFinite(feature.direction)){
              ctx.save();ctx.translate(p.x,p.y);ctx.rotate((feature.direction-this.bearing)*Math.PI/180);
              ctx.scale(size,size);
              ctx.moveTo(0,-12);ctx.lineTo(6,-4);ctx.lineTo(6,10);ctx.lineTo(-6,10);ctx.lineTo(-6,-4);ctx.closePath();
              ctx.restore();
            }else ctx.arc(p.x,p.y,radius,0,2*Math.PI);
            ctx.fillStyle=color;ctx.strokeStyle='#123d47';ctx.lineWidth=selected?2:1.4;
            if(feature.stale){ctx.fillStyle='#e0e9e9';ctx.fill();ctx.strokeStyle='#607983';ctx.lineWidth=selected?2:1.2;ctx.stroke();}
            else {ctx.fill();ctx.stroke();}
            if(selected){ctx.beginPath();ctx.arc(p.x,p.y,18,0,2*Math.PI);ctx.strokeStyle='#092f3b';ctx.lineWidth=2;ctx.stroke()}
            this.hits.push({id:feature.id,x:p.x,y:p.y,r:feature.type==='vessel'?22:radius,popup:feature.popup,onSelect:feature.onSelect,actions:feature.actions,label:feature.label,stale:feature.stale});
          }
        }
      }
      if(this.zoom>=10)this.drawVesselLabels();
    }
    drawVesselLabels(){
      const ctx=this.featureCtx,boats=this.hits.filter(h=>h.label&&h.x>=0&&h.y>=0&&h.x<=this.width&&h.y<=this.height);
      ctx.save();ctx.font='600 11px system-ui';ctx.textBaseline='middle';
      for(const hit of [...boats].reverse()){
        const text=String(hit.label).slice(0,25),width=ctx.measureText(text).width+12,top=hit.y-11;
        for(const left of [hit.x+16,hit.x-16-width]){
          const right=left+width,bottom=top+22;
          if(left<4||right>this.width-4||top<4||bottom>this.height-4)continue;
          if(this.labelHits.some(b=>left<b.right+3&&right>b.left-3&&top<b.bottom+3&&bottom>b.top-3))continue;
          if(boats.some(b=>b!==hit&&b.x+12>left&&b.x-12<right&&b.y+14>top&&b.y-14<bottom))continue;
          ctx.fillStyle='rgba(247,251,251,.94)';ctx.fillRect(left,top,width,22);
          ctx.fillStyle=hit.stale?'#526977':'#123e4b';ctx.fillText(text,left+6,hit.y);
          this.labelHits.push({left,right,top,bottom,hit});break;
        }
      }
      ctx.restore();
    }
    destroy() {this.heatWorker?.terminate();clearTimeout(this.heatTimer);clearTimeout(this.viewChangeTimer);cancelAnimationFrame(this.renderFrame);cancelAnimationFrame(this.featureFrame);this.observer.disconnect();this.target.remove()}
  }
  window.WhaleHeatDistribution=heatDistribution;
  window.WhaleHeatPalette=[[102,143,161],[48,145,160],[44,168,141],[236,183,72],[221,100,43]];
  window.WhaleMap=WhaleMap;
  window.WhaleMapGeo={project,unproject};
})();
