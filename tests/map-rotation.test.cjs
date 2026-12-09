const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const scope={window:{},Date,Number,Math,Map};
vm.runInNewContext(fs.readFileSync('map-core.js','utf8'),scope);
function map(bearing=0){return Object.assign(Object.create(scope.window.WhaleMap.prototype),{
  width:390,height:400,center:[70.05,21.5],zoom:9,bearing,bounds:[[-85,-180],[85,180]],
  popup:{hidden:true},render(){},following:null
})}
const close=(a,b)=>assert.ok(Math.abs(a-b)<1e-7,`${a} != ${b}`);
test('screen and geographic coordinates round-trip at every map rotation',()=>{
  for(const bearing of [0,30,90,180,270,359]){
    const m=map(bearing);
    for(const [lat,lon] of [[70.05,21.5],[69.9,20.9],[70.2,22.1]]){
      const p=m.toScreen(lat,lon),c=m.toGeo(p.x,p.y);close(c.lat,lat);close(c.lon,lon);
    }
  }
});
test('eastbound vessel points up on an east-up map',()=>{
  const m=map(90),p=m.toScreen(70.05,21.6);close(p.x,m.width/2);assert.ok(p.y<m.height/2);
});
test('zoom keeps the touched location anchored while rotated',()=>{
  const m=map(47),point={x:64,y:143},before=m.toGeo(point.x,point.y);
  m.zoomAt(point,10);const after=m.toGeo(point.x,point.y);close(before.lat,after.lat);close(before.lon,after.lon);
});
test('two-finger translation can keep a geographic anchor under its new midpoint',()=>{
  const m=map(),anchor=m.toGeo(110,120);m.bearing=63;m.placeAt(anchor,{x:140,y:220});
  const p=m.toScreen(anchor.lat,anchor.lon);close(p.x,140);close(p.y,220);
});
test('follow uses moving course, rejects missing direction and stale AIS',()=>{
  const m=map(),v={mmsi:123,name:'Test boat',lat:70,lon:21,course:90,heading:75,speed:10,ts:new Date().toISOString()};
  assert.equal(m.followBoat(v),true);assert.equal(m.bearing,90);assert.equal(m.following,'123');
  m.zoom=8;m.syncFollowing([v]);assert.equal(m.zoom,8);
  assert.equal(m.boatBearing({...v,speed:0}),75);
  assert.equal(m.followBoat({...v,ts:'2020-01-01'}),false);
  assert.equal(m.followBoat({...v,heading:511,course:360}),false);
  m.host={dispatchEvent(){}};scope.CustomEvent=class {};
  m.syncFollowing([v],false);assert.equal(m.following,null);
});

test('automatic following updates preserve an open vessel popup',()=>{
 const m=map();m.updateCompass=()=>{};m.setView=function(coords){this.center=coords;this.popup.hidden=true;};
 const v={mmsi:1,name:'Test',lat:70.05,lon:21.5,course:90,speed:4,ts:new Date().toISOString()};
 assert.equal(m.followBoat(v),true);m.popup.hidden=false;
 assert.equal(m.followBoat({...v,lon:21.501}),true);assert.equal(m.popup.hidden,false);
});

test('touching a boat selects it over a nearby marker drawn later',()=>{
 const m=map();m.hits=[{id:'990000118',x:592.2515,y:381.5888,r:22},{id:'990000117',x:607.6933,y:389.1554,r:22}];
 assert.equal(m.pickHit({x:592.2515,y:381.5888}).id,'990000118');
 assert.equal(m.pickHit({x:607.6933,y:389.1554}).id,'990000117');
 assert.equal(m.pickHit({x:100,y:100}),null);
});
test('coincident marker centers select the visually topmost marker',()=>{
 const m=map();m.hits=[{id:'old',x:100,y:100,r:22},{id:'recent',x:100,y:100,r:22}];
 assert.equal(m.pickHit({x:100,y:100}).id,'recent');
});
test('following pauses once the displayed report is no longer recent',()=>{
 const m=map();m.updateCompass=()=>{};m.setView=()=>{};
 assert.equal(m.followBoat({mmsi:1,lat:70,lon:21,course:90,speed:8,ts:new Date(Date.now()-125000).toISOString()}),false);
});


test('tapping a vessel name opens that vessel; a marker still takes priority',()=>{
 const m=map(),boat={id:'ais:990000115',x:100,y:100,r:22};
 m.hits=[boat];m.labelHits=[{left:116,right:180,top:89,bottom:111,hit:boat}];
 assert.equal(m.pickHit({x:170,y:100}).id,boat.id);
 m.hits.push({id:'other',x:170,y:100,r:22});
 assert.equal(m.pickHit({x:170,y:100}).id,'other');
});


test('every overlapping AIS target remains available in the boat chooser',()=>{
 const m=map(),a={id:'ais:990000115',label:'EXAMPLE D',x:100,y:100,r:22},b={id:'ais:257130510',label:'EXAMPLE E',x:87,y:100,r:22};
 m.hits=[a,b,{id:'ais:3',x:170,y:100,r:22},{id:'sighting',x:100,y:100,r:9}];
 assert.deepEqual(Array.from(m.nearbyVessels(a),v=>v.id),[a.id,b.id]);
 assert.equal(m.nearbyVessels({id:'sighting'}).length,0);
});


test('distance scale matches map geography while rotated and changes with zoom',()=>{
 const m=map();m.center=[70.05,21.7];m.width=400;m.height=600;m.zoom=10;m.bearing=14;
 const scale=m.mapScale(),a=m.toGeo(m.width/2,m.height/2),b=m.toGeo(m.width/2+scale.pixels,m.height/2),rad=Math.PI/180;
 const h=Math.sin((b.lat-a.lat)*rad/2)**2+Math.cos(a.lat*rad)*Math.cos(b.lat*rad)*Math.sin((b.lon-a.lon)*rad/2)**2;
 const metres=2*6378137*Math.asin(Math.sqrt(h));
 assert.ok(Math.abs(metres-scale.metres)/scale.metres<.002);
 assert.ok(scale.pixels<=96);assert.ok(scale.label.endsWith(' km'));
 m.zoom=9;assert.ok(m.mapScale().metres>scale.metres);
});
