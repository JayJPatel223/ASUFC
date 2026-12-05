const {test}=require('node:test'); const assert=require('node:assert/strict'); const {cents,money,makeApi}=require('../.test-build/api.cjs');
test('exact cents',()=>{assert.equal(cents('250.01'),25001);assert.equal(cents('0.1'),10);assert.equal(cents('0'),0)});
test('invalid monetary amounts',()=>{for(const v of ['-1','1.001','1e3','','10000000001'])assert.throws(()=>cents(v))});
test('CAD format',()=>assert.match(money(25000),/250\.00/));
test('authenticated write request',async()=>{global.fetch=async(url,opts)=>{assert.equal(url,'/api/transactions');assert.equal(opts.method,'POST');assert.equal(opts.headers['X-ASUFC-Request'],'1');assert.equal(opts.credentials,'same-origin');assert.equal(opts.headers.Authorization,undefined);assert.deepEqual(JSON.parse(opts.body),{cents:25000});return Response.json({id:1})};assert.deepEqual(await makeApi()('/transactions','POST',{cents:25000}),{id:1})});
test('server validation errors surfaced',async()=>{global.fetch=async()=>Response.json({detail:'Insufficient budget'},{status:422});await assert.rejects(makeApi()('/transactions'),/Insufficient budget/)});
test('unauthorized response',async()=>{global.fetch=async()=>new Response('',{status:401});await assert.rejects(makeApi()('/programs'),/Staff session expired/)});
test('unreachable service is explained without implying a partial save',async()=>{
 for(const status of [502,503,504]){global.fetch=async()=>new Response('Bad gateway',{status});await assert.rejects(makeApi()('/funding'),/could not be reached.*saved completely or not at all/)}
 global.fetch=async()=>{throw new TypeError('Failed to fetch')};await assert.rejects(makeApi()('/transactions','POST',{}),/refresh to check whether your last change was recorded/);
 global.fetch=async()=>Response.json({detail:'The finance database is unavailable.'},{status:503});await assert.rejects(makeApi()('/funding'),/finance database is unavailable/);
});
