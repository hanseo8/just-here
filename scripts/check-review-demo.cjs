const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync('web/review-demo.js','utf8');
function boot(path){
  const originalStorage={getItem:()=> 'REAL-IDENTITY-NOT-FOR-DEMO'};
  let realRequests=0;
  const window={localStorage:originalStorage,sessionStorage:originalStorage,fetch:()=>{realRequests++;throw Error('network escaped');}};
  const context={window,location:{pathname:path,href:'https://justthis.co.kr'+path},document:{addEventListener:()=>{}},Map,URL,Response,FormData,Date,JSON,Number,String};
  vm.runInNewContext(source,context);
  return {window,originalStorage,requests:()=>realRequests};
}
(async()=>{
  const normal=boot('/my');assert.equal(normal.window.localStorage,normal.originalStorage);
  const demo=boot('/review-demo');assert.notEqual(demo.window.localStorage,demo.originalStorage);
  assert.equal(demo.window.localStorage.getItem('jh_uid'),null);
  const api=async(path,body)=>{const r=await demo.window.fetch(path,body?{method:'POST',body:JSON.stringify(body)}:{});return [r.status,await r.json()];};
  const [,guest]=await api('/v1/auth/guest',{});assert.equal(guest.guest_token,'DEMO-NOT-A-SERVER-CREDENTIAL');
  assert.equal((await api('/v1/rewards/me'))[1].identity.verified,false);
  await api('/v1/rewards/identity/complete',{});
  assert.equal((await api('/v1/rewards/me'))[1].identity.verified,true);
  for(const path of ['/v1/admin/rewards','/v1/me/deletion','https://evil.example/anything','/v1/unknown'])assert.equal((await api(path,{}))[0],403);
  assert.equal(demo.requests(),0);
  assert.equal(boot('/review-demo').window.localStorage.getItem('jh_uid'),null);
  const bundle=fs.readFileSync('mobile/scripts/bundle.cjs','utf8');assert.ok(bundle.includes("'review-demo.js'"));
  assert.ok(bundle.includes('connect-src &#39;none&#39;'));
  assert.ok(fs.readFileSync('web/rewards.html','utf8').includes('href="/review-demo"'));
  console.log('PASS demo isolation: no customer storage, no network fallback, invalid production credentials, unknown/admin/deletion requests denied; normal MY unchanged.');
})().catch(e=>{console.error(e);process.exitCode=1;});
