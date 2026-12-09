const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
function setup(){
 const images=[],timers=new Map();let now=1000,id=0;
 const context={window:{},Date:{now:()=>now},Image:class {constructor(){images.push(this)}},setTimeout:fn=>{timers.set(++id,fn);return id},clearTimeout:n=>timers.delete(n)};
 vm.runInNewContext(fs.readFileSync('tile-loader.js','utf8'),context);
 const loader=new context.window.WhaleTileLoader();
 return {loader,images,advance:ms=>now+=ms};
}
const item=(key,done=()=>{})=>({key,url:key,priority:0,done});
test('tile queue caps concurrency and discards downloads outside the new view',()=>{
 const {loader,images}=setup();loader.update(['a','b','c','d','e'].map(x=>item(x)),2);
 assert.equal(images.length,2);loader.update([item('z')],2);images[0].onload();
 assert.equal(images.length,3);assert.equal(images[2].src,'z');images[1].onload();images[2].onload();
 assert.equal(images.length,3);loader.destroy();
});
test('tile failures back off and can recover instead of remaining permanently blank',()=>{
 const {loader,images,advance}=setup();let ready=0;loader.update([item('a',()=>ready++)]);images[0].onerror();
 for(let i=0;i<20;i++)loader.update([item('a',()=>ready++)]);assert.equal(images.length,1);
 advance(4001);loader.pump();assert.equal(images.length,2);images[1].onload();assert.equal(ready,1);assert.equal(loader.failures.size,0);loader.destroy();
});
test('slow link uses only one active map download and no direct-provider fallback',()=>{
 const {loader,images}=setup();loader.update([item('/map/tiles/a'),item('/map/tiles/b')],1);
 assert.equal(images.length,1);images[0].onerror();assert.equal(images[0].src,'/map/tiles/a');assert.equal(images.length,2);loader.destroy();
});
