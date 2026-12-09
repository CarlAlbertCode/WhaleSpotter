const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const scope={window:{}};
vm.runInNewContext(fs.readFileSync('map-core.js','utf8'),scope);
const distribution=scope.window.WhaleHeatDistribution;
const cells=scores=>scores.map((s,i)=>[0,i,s]);
test('small score differences get strong contrast without changing scores',()=>{
 const input=cells(Array.from({length:101},(_,i)=>42+i/10)),before=JSON.stringify(input),d=distribution(input);
 assert.ok(d.rank(42)<.01);assert.ok(d.rank(52)>.99);assert.equal(JSON.stringify(input),before);
 assert.equal(d.strongerThan(52),99);assert.equal(d.cutoff,51);
});
test('equal and zero scores never invent a best patch',()=>{
 for(const score of [0,42]){const d=distribution(cells(Array(100).fill(score)));assert.equal(d.flat,true);assert.equal(d.strongerThan(score),0)}
});
test('ties have the same color and rank regardless of order',()=>{
 const d=distribution(cells([20,30,30,30,40]));assert.equal(d.rank(30),.5);assert.equal(d.strongerThan(30),20);
 const reversed=distribution(cells([40,30,30,30,20]));assert.equal(reversed.rank(30),d.rank(30));
});
test('a single outlier does not flatten the remaining differences',()=>{
 const d=distribution(cells([...Array.from({length:100},(_,i)=>20+i/100),100]));
 assert.ok(d.rank(20.9)-d.rank(20.1)>.7);assert.equal(d.close,true);
});
test('invalid and empty inputs cannot make an invalid display scale',()=>{
 const d=distribution(cells([NaN,Infinity]));assert.equal(d.count,0);assert.equal(d.flat,true);assert.equal(d.rank(30),0);
});

const sample=scope.window.WhaleHeatSample;
const grid={width:3,height:3};
const ledger=(y,x,score)=>[y,x,score,score*.4,score*.6,0,0,0,0,0,1,null,0,1,5,8,0,null];
test('fine heatmap follows local gradients with the same evidence total',()=>{
 const cells=[ledger(1,1,20),ledger(1,2,60),ledger(2,1,40),ledger(2,2,80)],lookup=new Map(cells.map(c=>[c[0]*3+c[1],c]));
 const value=sample(lookup,grid,1,1,.75,.75),detail=sample(lookup,grid,1,1,.75,.75,true);
 assert.equal(value,35);assert.equal(detail[2],35);assert.equal(detail.slice(3,10).reduce((a,b)=>a+b),35);
 assert.equal(lookup.get(4)[2],20);
});
test('fine heatmap never crosses a diagonal land corner or colors missing water',()=>{
 const lookup=new Map([[4,ledger(1,1,20)],[8,ledger(2,2,100)]]);
 assert.equal(sample(lookup,grid,1,1,.9,.9),20);assert.equal(sample(lookup,grid,1,2),null);
});
test('fine heatmap stays within neighboring scores and preserves flat fields',()=>{
 const lookup=new Map(Array.from({length:9},(_,i)=>[i,ledger(Math.floor(i/3),i%3,42)]));
 for(const y of [.1,.5,.9])for(const x of [.1,.5,.9])assert.ok(Math.abs(sample(lookup,grid,1,1,y,x)-42)<1e-9);
});


test('herring contribution remains in the interpolated evidence total',()=>{
 const a=ledger(1,1,20),b=ledger(1,2,40);
 a[19]=5;b[19]=15;a[22]=2;b[22]=9;a[2]+=5;b[2]+=15;
 const lookup=new Map([[4,a],[5,b]]),detail=sample(lookup,grid,1,1,.5,.75,true);
 assert.ok(detail[19]>5&&detail[19]<15);
 assert.ok(detail[22]>2&&detail[22]<9);assert.ok(detail[22]<=detail[19]);
 assert.ok(Math.abs(detail[2]-(detail.slice(3,10).reduce((x,y)=>x+y,0)+detail[19]))<1e-8);
 assert.ok(Math.abs(detail[2]-sample(lookup,grid,1,1,.5,.75))<1e-8);
});
