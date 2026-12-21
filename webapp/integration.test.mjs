import {test} from 'node:test';
import assert from 'node:assert/strict';
import {mkdirSync,mkdtempSync,readFileSync,writeFileSync,rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {execFileSync} from 'node:child_process';
import https from 'node:https';
import {createApp,loadCollector} from './server.mjs';

test('actual dashboard HTTP -> native HTTPS node client -> allowlisted evidence',async()=>{
  const root=mkdtempSync(join(tmpdir(),'pveshare-dashboard-integration-'));let node,app;
  const keydir=join(root,'tls');mkdirSync(keydir);
  const openssl=(...args)=>execFileSync('openssl',args,{cwd:keydir,stdio:'ignore'});
  const read=f=>readFileSync(join(keydir,f));
  const listen=s=>new Promise((r,j)=>{s.once('error',j);s.listen(0,'127.0.0.1',r);});
  const stop=s=>s?new Promise(r=>{s.closeAllConnections();s.close(r);}):Promise.resolve();
  try{
    for(const ca of ['server-ca','client-ca'])openssl('req','-x509','-newkey','rsa:2048','-nodes','-days','1','-subj','/CN='+ca,'-keyout',ca+'.key','-out',ca+'.crt');
    for(const [name,ca,usage,san] of [['node','server-ca','serverAuth','IP:127.0.0.1'],['backend','client-ca','clientAuth','DNS:backend']]){
      writeFileSync(join(keydir,'ext'),'basicConstraints=CA:FALSE\nextendedKeyUsage='+usage+'\nsubjectAltName='+san+'\n');
      openssl('req','-newkey','rsa:2048','-nodes','-subj','/CN='+name,'-keyout',name+'.key','-out',name+'.csr');
      openssl('x509','-req','-in',name+'.csr','-CA',ca+'.crt','-CAkey',ca+'.key','-CAcreateserial','-days','1','-extfile','ext','-out',name+'.crt');
    }
    let requests=[];
    node=https.createServer({key:read('node.key'),cert:read('node.crt'),ca:read('client-ca.crt'),requestCert:true,rejectUnauthorized:true},(req,res)=>{
      requests.push(req.url);
      // Delay ensures simultaneous dashboard requests join the same in-flight observation.
      setTimeout(()=>{
        res.writeHead(200,{'content-type':'application/json'});
        res.end(JSON.stringify({ok:true,schema_version:1,read_only:true,node:'a',mode:'standalone',membership:null,
          observed_at:new Date().toISOString(),catalog_fingerprint:'a'.repeat(64),attachment_catalog:{fingerprint:'b'.repeat(64)},
          probes:{connectivity_requested:req.url.endsWith('extended=true'),vm_requested:false},warning_count:0,inventory_complete_for_absence:true,
          shares:[{id:'x',registration:'present',observed:{id:'x',name:'testshare',mount_state:'matching',mounted:true,nas_reachable:null,secret:'do-not-forward'}}],attachments:[]}));
      },100);
    });
    await listen(node);
    writeFileSync(join(root,'nodes.json'),JSON.stringify({anchor:'a',nodes:[{node:'a',host:'127.0.0.1',port:node.address().port}]}));
    app=createApp({collector:loadCollector(root)});await listen(app);
    const url='http://127.0.0.1:'+app.address().port,headers={'X-PVEShare-UI':'1'};
    for(const route of ['/','/app.js','/api/v1/health'])assert.equal((await fetch(url+route)).status,200);
    assert.equal(requests.length,0);
    const pair=await Promise.all([fetch(url+'/api/v1/dashboard',{headers}),fetch(url+'/api/v1/dashboard',{headers})]);
    for(const r of pair){assert.equal(r.status,200);const d=await r.json();assert.equal(d.current_node_count,1);assert.equal(d.nodes[0].shares[0].name,'testshare');assert.ok(!JSON.stringify(d).includes('do-not-forward'));}
    assert.deepEqual(requests,['/api/v1/status']);
    const ext=await fetch(url+'/api/v1/dashboard?extended=true',{headers});
    assert.equal((await ext.json()).kind,'extended');
    assert.deepEqual(requests,['/api/v1/status','/api/v1/status?extended=true']);
    await stop(node);node=null;
    const failure=await fetch(url+'/api/v1/dashboard',{headers});const data=await failure.json();
    assert.equal(data.current_node_count,0);assert.equal(data.nodes[0].shares,null);assert.equal(data.nodes[0].current,false);
  }finally{await stop(app);await stop(node);rmSync(root,{recursive:true,force:true});}
});
