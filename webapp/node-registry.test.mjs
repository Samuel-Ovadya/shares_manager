import {test} from 'node:test';
import assert from 'node:assert/strict';
import {mkdtempSync,rmSync,readFileSync} from 'node:fs';
import {join} from 'node:path';
import {tmpdir} from 'node:os';
import {createRegistry} from './node-registry.mjs';
import {createApp} from './server.mjs';

const config={transport:'http',nodes:[],registration:{enabled:true,allowed_cidrs:['192.168.20.0/24']}};
const health=({node})=>({ok:true,read_only:true,schema_version:1,api_version:1,node});
test('private enrollment binds actual peer, persists, is idempotent and denies conflicts',async()=>{
  const dir=mkdtempSync(join(tmpdir(),'pveshare-registry-')),path=join(dir,'registry.json');
  let calls=0;
  const request=async(e,k,o)=>{calls++;assert.equal(k,'health');assert.equal(e.port,9080);assert.equal(o.timeoutMs,3000);return health(e);};
  try{
    const registry=createRegistry(config,path,{request});
    const msg={schema_version:1,node:'node-a'};
    assert.equal(registry.isConfigured(),false);
    await assert.rejects(registry.register('192.168.21.1',msg),{code:'registration-peer-denied'});
    await assert.rejects(registry.register('192.168.20.21',{...msg,host:'192.168.20.1'}),{code:'invalid-registration'});
    assert.equal(calls,0);
    assert.equal((await registry.register('::ffff:192.168.20.21',msg)).changed,true);
    assert.equal(registry.getConfig().anchor,'node-a');
    assert.deepEqual(registry.getConfig().nodes,[{node:'node-a',host:'192.168.20.21',port:9080}]);
    assert.equal((await registry.register('192.168.20.21',msg)).changed,false);
    await assert.rejects(registry.register('192.168.20.22',msg),{code:'registration-conflict'});
    await assert.rejects(registry.register('192.168.20.21',{...msg,node:'another'}),{code:'registration-conflict'});
    assert.equal(calls,2);
    assert.equal(JSON.parse(readFileSync(path)).nodes.length,1);
    const reopened=createRegistry(config,path,{request});
    assert.deepEqual(reopened.getConfig(),registry.getConfig());
    assert.throws(()=>createRegistry({...config,registration:{enabled:true,allowed_cidrs:['192.168.21.0/24']}},path));
  }finally{rmSync(dir,{recursive:true,force:true});}
});
test('health mismatch cannot publish; explicit enrollment required',async()=>{
  const dir=mkdtempSync(join(tmpdir(),'pveshare-registry-')),path=join(dir,'registry.json');
  try{
    assert.equal(createRegistry({nodes:[]},path),null);
    const r=createRegistry(config,path,{request:async()=>health({node:'foreign'})});
    await assert.rejects(r.register('192.168.20.21',{schema_version:1,node:'node-a'}),{code:'node-health-unverified'});
    assert.equal(r.isConfigured(),false);
    assert.throws(()=>readFileSync(path),{code:'ENOENT'});
    assert.throws(()=>createRegistry({...config,registration:{enabled:true,allowed_cidrs:['0.0.0.0/0']}},path));
  }finally{rmSync(dir,{recursive:true,force:true});}
});
test('browser/proxy requests cannot enroll; route uses TCP peer not forwarded address',async()=>{
  let calls=0;
  const s=createApp({registry:{register(peer,msg){calls++;assert.equal(peer,'127.0.0.1');assert.equal(msg.node,'node-a');return {ok:true};}}});
  await new Promise(r=>s.listen(0,'127.0.0.1',r));
  const url='http://127.0.0.1:'+s.address().port+'/api/v1/nodes/register';
  const post=headers=>fetch(url,{method:'POST',headers:{'Content-Type':'application/json',...headers},body:JSON.stringify({schema_version:1,node:'node-a'})});
  try{
    // fetch adds sec-fetch-mode, but not sec-fetch-site in Node; explicit browser/proxy signals denied.
    assert.equal((await post({Origin:'http://example.test'})).status,403);
    assert.equal((await post({'X-Forwarded-For':'192.168.20.21'})).status,403);
    assert.equal(calls,0);
    assert.equal((await post({})).status,200);
    assert.equal(calls,1);
  }finally{s.closeAllConnections();await new Promise(r=>s.close(r));}
});
