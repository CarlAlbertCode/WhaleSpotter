(() => {
 'use strict';
 function merge(previous, incoming) {
  const boats=new Map((incoming.delta||incoming.complete===false?previous?.vessels||[]:[]).map(v=>[String(v.mmsi),v]));
  for(const v of incoming.vessels||[]){
   const old=boats.get(String(v.mmsi));
   if(!old||Date.parse(v.ts)>=Date.parse(old.ts))boats.set(String(v.mmsi),v);
  }
  return {...incoming,vessels:[...boats.values()]};
 }
 function ageSeconds(v, now=Date.now()) {
  const ms=now-Date.parse(v.ts);return Number.isFinite(ms)?Math.max(0,Math.floor(ms/1000)):null;
 }
 function isRecent(v, available=true, now=Date.now()) {
  const age=ageSeconds(v,now);return available&&age!==null&&age<120;
 }
 function summarize(vessels, available=true, inView=()=>true, now=Date.now()) {
  const visible=vessels.filter(inView),recent=visible.filter(v=>isRecent(v,available,now)).length;
  return {total:visible.length,recent,old:visible.length-recent};
 }
 window.WhaleLive={merge,ageSeconds,isRecent,summarize};
})();
