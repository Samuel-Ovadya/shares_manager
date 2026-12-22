import {test} from 'node:test';
import assert from 'node:assert/strict';
import {createApp} from './server.mjs';
async function withServer(collector,fn){
  const s=createApp({collector});await new Promise((r,j)=>{s.once('error',j);s.listen(0,'127.0.0.1',r);});
  try{await fn('http://127.0.0.1:'+s.address().port);}finally{s.closeAllConnections();await new Promise(r=>s.close(r));}
}
const headers={'X-PVEShare-UI':'1'};
test('unconfigured WebApp renders, health is honest and dashboard unavailable',async()=>{
  await withServer(null,async url=>{
    let r=await fetch(url+'/');assert.equal(r.status,200);assert.match(await r.text(),/Share inventory/);
    assert.match(r.headers.get('content-security-policy'),/frame-ancestors 'none'/);
    r=await fetch(url+'/api/v1/health');assert.deepEqual(await r.json(),{ok:true,configured:false,read_only:true});
    r=await fetch(url+'/api/v1/dashboard',{headers});assert.equal(r.status,503);
    assert.deepEqual(await r.json(),{error:'node-source-not-configured'});
  });
});
test('static, health, invalid route/method and cross-origin requests do not probe',async()=>{
  let calls=0;
  await withServer({collect(){calls++;}},async url=>{
    for(const path of ['/','/style.css','/app.js','/api/v1/health'])assert.equal((await fetch(url+path)).status,200);
    assert.equal((await fetch(url+'/api/v1/dashboard')).status,403);
    assert.equal((await fetch(url+'/api/v1/dashboard',{headers:{...headers,'Sec-Fetch-Site':'cross-site'}})).status,403);
    assert.equal((await fetch(url+'/api/v1/dashboard?node=x',{headers})).status,404);
    assert.equal((await fetch(url+'/api/v1/dashboard',{method:'POST',headers})).status,405);
    assert.equal(calls,0);
  });
});
test('allowlisted browser projection, base and explicit extended, unknown evidence',async()=>{
  const kinds=[];
  await withServer({async collect(kind){kinds.push(kind);return {kind,generated_at:new Date().toISOString(),roster_verified:true,current_node_count:1,expected_node_count:2,nodes:[
    {node:'a',current:true,evidence:{private_secret:'do not forward',shares:[{id:'abc',observed:{name:'work',mount_state:'matching',secret:'hidden'},registration:'present'}],attachments:[]}},
    {node:'b',current:false,error:'timeout',evidence:null}
  ]};}},async url=>{
    for(const query of ['','?extended=true']){
      const r=await fetch(url+'/api/v1/dashboard'+query,{headers});assert.equal(r.status,200);
      const d=await r.json();assert.equal(d.nodes[0].shares[0].name,'work');assert.equal(d.nodes[1].shares,null);
      assert.equal(d.nodes[1].error,'timeout');assert.ok(!JSON.stringify(d).includes('secret'));
    }
    assert.deepEqual(kinds,['base','extended']);
  });
});
test('collector failure has bounded typed error',async()=>{
  await withServer({async collect(){throw Error('PRIVATE_ERROR');}},async url=>{
    const r=await fetch(url+'/api/v1/dashboard',{headers});assert.equal(r.status,503);assert.deepEqual(await r.json(),{error:'observation-unavailable'});
  });
});
test('desired unregistered attachments remain visible with policy separate from runtime',async()=>{
  const id='b'.repeat(32);
  const collector={async collect(){return {kind:'base',mode:'standalone',generated_at:new Date().toISOString(),nodes:[
    {node:'a',current:true,evidence:{node:'a',shares:[],attachments:[],attachment_catalog:{definitions:[
      {id,owner_node:'a',registration:'not-observed',share_assignment:'assigned',findings:[],desired:{id,revision:1,share_id:'a'.repeat(32),type:'lxc',vmid:'111',guest_path:'/mnt/media',desired_attached:false,startup_enabled:false}}
    ]}}}]};}};
  await withServer(collector,async url=>{
    const r=await fetch(url+'/api/v1/dashboard',{headers});assert.equal(r.status,200);
    const a=(await r.json()).nodes[0].attachments[0];
    assert.equal(a.id,id);assert.equal(a.desired_revision,1);assert.equal(a.ownership,'local');
    assert.equal(a.configured,null);assert.equal(a.runtime,null);assert.equal(a.desired_attached,false);
  });
});
