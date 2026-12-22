import {test} from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import {mkdtempSync,writeFileSync,rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {createApp} from './server.mjs';
import {loadWriter} from './write-client.mjs';
test('explicit origin gate and configured-node write forwarding',async()=>{
  const dir=mkdtempSync(join(tmpdir(),'pveshare-write-'));let api,app,calls=0;
  const listen=s=>new Promise((r,j)=>{s.once('error',j);s.listen(0,'127.0.0.1',r);});
  const stop=s=>s?new Promise(r=>{s.closeAllConnections();s.close(r);}):Promise.resolve();
  try{
    api=http.createServer((req,res)=>{calls++;assert.equal(req.url,'/api/v1/write');assert.equal(req.method,'POST');
      const chunks=[];req.on('data',b=>chunks.push(b));req.on('end',()=>{
        const m=JSON.parse(Buffer.concat(chunks));
        res.writeHead(200,{'Content-Type':'application/json'});
        if(m.command==='provision-credentials'){
          assert.deepEqual(m,{command:'provision-credentials',node:'a',share_id:'a'.repeat(32),
            expected_revision:1,username:'fake-user',password:'fake-secret'});
          res.end(JSON.stringify({ok:true,credential:{readiness:'provisioned',changed:true},
            unexpected:'fake-secret'}));
        }else res.end('{"ok":true}');
      });});
    await listen(api);
    const origin='https://admin.example.test', alternate=origin+':444';
    writeFileSync(join(dir,'nodes.json'),JSON.stringify({transport:'http',enable_writes:true,write_origins:[origin,alternate],anchor:'a',nodes:[{node:'a',host:'127.0.0.1',port:api.address().port}]}));
    app=createApp({writer:loadWriter(dir)});await listen(app);
    const url='http://127.0.0.1:'+app.address().port+'/api/v1/ops';
    const send=(message,orig)=>fetch(url,{method:'POST',headers:{'X-PVEShare-UI':'1','Content-Type':'application/json',Origin:orig},body:JSON.stringify(message)});
    assert.equal((await send({command:'catalog',node:'a'},'https://wrong.test')).status,403);
    assert.equal((await send({command:'catalog',node:'b'},origin)).status,400);
    assert.equal((await send({command:'exec',node:'a'},origin)).status,400);
    assert.equal((await send({command:'catalog',node:'a'},origin+':445')).status,403);
    assert.equal(calls,0);
    assert.equal((await send({command:'catalog',node:'a'},origin)).status,200);assert.equal(calls,1);
    assert.equal((await send({command:'catalog',node:'a'},alternate)).status,200);assert.equal(calls,2);
    const provision={command:'provision-credentials',node:'a',share_id:'a'.repeat(32),
      expected_revision:1,username:'fake-user',password:'fake-secret'};
    assert.equal((await send(provision,'https://wrong.test')).status,403);
    assert.equal((await send({...provision,node:'b'},origin)).status,400);
    assert.equal(calls,2);
    const provisioned=await send(provision,alternate);
    assert.equal(provisioned.status,200);
    assert.deepEqual(await provisioned.json(),{ok:true,credential:{readiness:'provisioned',
      authentication_verified:false,changed:true}});
    assert.equal(calls,3);
  }finally{await stop(app);await stop(api);rmSync(dir,{recursive:true,force:true});}
});

test('legacy origin accepted; malformed or ambiguous allowlist rejected',()=>{
  const dir=mkdtempSync(join(tmpdir(),'pveshare-origin-'));
  const base={transport:'http',enable_writes:true,anchor:'a',nodes:[{node:'a',host:'127.0.0.1',port:9080}]};
  const origin='https://admin.example.test';
  try{
    const load=extra=>{writeFileSync(join(dir,'nodes.json'),JSON.stringify({...base,...extra}));return loadWriter(dir);};
    const legacy=load({write_origin:origin});
    assert.equal(legacy.allowsOrigin(origin),true);
    assert.equal(legacy.allowsOrigin(origin+':444'),false);
    for(const extra of [{write_origins:[]},{write_origins:[origin,origin]},{write_origins:[origin+'/']},
      {write_origins:['*']},{write_origins:[origin+':443']},{write_origins:['null']},
      {write_origin:origin,write_origins:[origin]}])assert.throws(()=>load(extra));
  }finally{rmSync(dir,{recursive:true,force:true});}
});
