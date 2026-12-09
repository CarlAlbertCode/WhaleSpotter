const test=require('node:test'),assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs');
const scope={window:{},Date,Number,Math,Map};vm.runInNewContext(fs.readFileSync('live-vessels.js','utf8'),scope);
const {merge,ageSeconds,isRecent,summarize}=scope.window.WhaleLive;
const boat=(mmsi,ts,lon)=>({mmsi,ts,lon,lat:70.07});
test('delta keeps stationary boats missing from the newest message batch',()=>{
 const first=merge(null,{vessels:[boat(1,'2026-11-12T10:00:00Z',21.9),boat(2,'2026-11-12T10:00:00Z',22.)]});
 const next=merge(first,{delta:true,vessels:[boat(1,'2026-11-12T10:00:05Z',21.91)]});
 assert.equal(next.vessels.length,2);assert.equal(next.vessels[0].lon,21.91);assert.equal(next.vessels[1].lon,22.);
});
test('a new process or expiry snapshot replaces old markers',()=>{
 const next=merge({vessels:[boat(1,'2026-11-12T10:00:00Z',21.9)]},{delta:false,vessels:[]});assert.equal(next.vessels.length,0);
});
test('older network responses cannot rewind markers',()=>{
 const current={vessels:[boat(1,'2026-11-12T10:00:05Z',21.91)]};
 const next=merge(current,{delta:true,vessels:[boat(1,'2026-11-12T10:00:00Z',21.9)]});assert.equal(next.vessels[0].lon,21.91);
});
test('seconds use the actual AIS timestamp, never the local refresh time',()=>{
 const v=boat(1,'2026-11-12T10:00:05Z',21.91);assert.equal(ageSeconds(v,Date.parse('2026-11-12T10:00:09Z')),4);
 assert.equal(ageSeconds({ts:'invalid'}),null);
});

test('only reports under two minutes are recent; disconnected positions stay last known',()=>{
 const now=Date.parse('2026-11-12T18:00:00Z');
 assert.equal(isRecent(boat(1,'2026-11-12T17:58:01Z',21.9),true,now),true);
 assert.equal(isRecent(boat(1,'2026-11-12T17:58:00Z',21.9),true,now),false);
 assert.equal(isRecent(boat(1,'2026-11-12T18:00:00Z',21.9),false,now),false);
});
test('freshness in another fjord cannot make old boats in this view appear recent',()=>{
 const now=Date.parse('2026-11-12T18:00:00Z'),boats=[boat(1,'2026-11-12T17:59:59Z',18.9),boat(2,'2026-11-12T14:08:50Z',21.84)];
 const result=summarize(boats,true,v=>v.lon>21,now);
 assert.equal(result.recent,0);assert.equal(result.old,1);assert.equal(result.total,1);
 assert.equal(summarize(boats,true,v=>v.lon>24,now).total,0);
});


test('an incomplete connecting response cannot erase saved boats',()=>{
 const previous={vessels:[boat(1,'2026-11-12T10:00:00Z',21.63)]};
 const starting=merge(previous,{vessels:[],delta:false,complete:false,cursor:'new:0'});
 assert.equal(starting.vessels.length,1);
 const ready=merge(starting,{vessels:[boat(2,'2026-11-12T10:01:00Z',21.64)],delta:false,complete:true,cursor:'new:2'});
 assert.deepEqual(Array.from(ready.vessels,v=>v.mmsi),[2]);
});
