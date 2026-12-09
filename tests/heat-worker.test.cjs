const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
function worker(){let result;const self={postMessage:x=>result=x};const scope={self,Float64Array,Float32Array,Uint32Array,Uint8Array,Uint8ClampedArray,Map};scope.importScripts=()=>{scope.window=self;vm.runInNewContext(fs.readFileSync('map-core.js','utf8'),scope);scope.WhaleHeatSample=self.WhaleHeatSample};vm.runInNewContext(fs.readFileSync('heat-worker.js','utf8'),scope);return {run:job=>{self.onmessage({data:job});assert.equal(result.error,undefined);return result},distribution:cells=>self.WhaleHeatDistribution(cells)}}
test('worker preserves interpolation, water mask and cached view updates',()=>{
 const w=worker(),grid={width:3,height:3},cells=[[0,0,20],[0,1,40],[1,0,60],[2,2,100]];
 const {rank,strongerThan,...stats}=w.distribution(cells),flat=new Float64Array(cells.flat());
 const result=w.run({id:1,grid,cells:flat.buffer,stats,tour:false,best:false});
 assert.equal(result.keys.length,4);assert.equal(result.pixels.length,144);
 const missing=((1*2)*6+1*2)*4;assert.equal(result.pixels[missing+3],0);
 assert.equal(result.pixels[3],166);assert.equal(result.pixels[((2*2)*6+2*2)*4+3],210);
 const again=w.run({id:2,grid,stats,tour:false,best:false});assert.deepEqual(result.pixels,again.pixels);
 const best=w.run({id:3,grid,stats,tour:true,best:true});assert.deepEqual([...best.keys],[8]);
});
