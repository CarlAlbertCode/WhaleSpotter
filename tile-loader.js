(() => {
 'use strict';
 class TileLoader {
  constructor(){this.wanted=new Map();this.active=new Map();this.failures=new Map();this.limit=3;this.timer=null;}
  update(items,limit=3){this.wanted=new Map(items.map(v=>[v.key,v]));this.limit=limit;this.pump();}
  retry(){this.failures.clear();this.pump();}
  pump(){
   clearTimeout(this.timer);this.timer=null;let next=Infinity;
   const ordered=[...this.wanted.values()].sort((a,b)=>a.priority-b.priority);
   for(const item of ordered){
    if(this.active.has(item.key))continue;
    const failure=this.failures.get(item.key),wait=(failure?.until||0)-Date.now();
    if(wait>0){next=Math.min(next,wait);continue;}
    if(this.active.size>=this.limit)break;
    const img=new Image();let finished=false;
    const finish=ok=>{
     if(finished)return;finished=true;clearTimeout(timer);this.active.delete(item.key);
     if(ok){this.failures.delete(item.key);this.wanted.delete(item.key);item.done(img);}
     else {const attempts=(this.failures.get(item.key)?.attempts||0)+1;this.failures.set(item.key,{attempts,until:Date.now()+Math.min(60000,4000*2**Math.min(attempts-1,4))});}
     this.pump();
    };
    const timer=setTimeout(()=>{finish(false);img.src='';},16000);
    this.active.set(item.key,{img,timer});img.onload=()=>finish(true);img.onerror=()=>finish(false);img.src=item.url;
   }
   if(Number.isFinite(next))this.timer=setTimeout(()=>this.pump(),Math.max(50,next));
   if(this.failures.size>256)for(const key of this.failures.keys()){if(!this.wanted.has(key))this.failures.delete(key);if(this.failures.size<=128)break;}
  }
  destroy(){clearTimeout(this.timer);this.wanted.clear();for(const {img,timer} of this.active.values()){clearTimeout(timer);img.onload=img.onerror=null;img.src='';}this.active.clear();}
 }
 window.WhaleTileLoader=TileLoader;
})();
