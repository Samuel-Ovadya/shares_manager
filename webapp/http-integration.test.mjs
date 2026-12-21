import {test} from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import {mkdtempSync,writeFileSync,rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {createApp,loadCollector} from './server.mjs';
test('explicit plain HTTP data source, no TLS files, no probes at health, actual dashboard request',async()=>{
  const dir=mkdtempSync(join(tmpdir(),'pveshare-http-'));let api,app,calls=0;
  const listen=s=>new Promise((r,j)=>{s.once('error',j);s.listen(0,'127.0.0.1',r);});
  const stop=s=>s?new Promise(r=>{s.closeAllConnections();s.close(r);}):Promise.resolve();
  try{
    api=http.createServer((req,res)=>{calls++;res.writeHead(200,{'content-type':'application/json'});
      res.end(JSON.stringify({ok:true,schema_version:1,read_only:true,node:'a',mode:'standalone',membership:null,observed_at:new Date().toISOString(),
      catalog_fingerprint:'a'.repeat(64),attachment_catalog:{fingerprint:'b'.repeat(64)},warning_count:0,inventory_complete_for_absence:true,
      probes:{connectivity_requested:req.url.endsWith('extended=true'),vm_requested:false},
      shares:[{id:'x',registration:'present',observed:{id:'x',name:'testshare',mount_state:'matching',mounted:true}}],attachments:[]}));});
    await listen(api);
    writeFileSync(join(dir,'nodes.json'),JSON.stringify({transport:'http',anchor:'a',nodes:[{node:'a',host:'127.0.0.1',port:api.address().port}]}));
    app=createApp({collector:loadCollector(dir)});await listen(app);
    const base='http://127.0.0.1:'+app.address().port;
    assert.equal((await fetch(base+'/api/v1/health')).status,200);assert.equal(calls,0);
    for(const query of ['','?extended=true']){
      const r=await fetch(base+'/api/v1/dashboard'+query,{headers:{'X-PVEShare-UI':'1'}});
      const d=await r.json();assert.equal(d.current_node_count,1);assert.equal(d.nodes[0].shares[0].name,'testshare');
    }
    assert.equal(calls,2);
  }finally{await stop(app);await stop(api);rmSync(dir,{recursive:true,force:true});}
});
