import {test} from 'node:test';
import assert from 'node:assert/strict';
import {validateConfig,validateResponse,DemandCollector,requestNode} from './node-client.mjs';
import {mkdtempSync,readFileSync,rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {execFileSync} from 'node:child_process';
import https from 'node:https';

const config={anchor:'a',nodes:[{node:'a',host:'127.0.0.1',port:9443},{node:'b',host:'127.0.0.2',port:9443}]};
const result=(node='a',patch={})=>({ok:true,read_only:true,schema_version:1,node,mode:'clustered',
  membership:{quorate:true,nodes:{a:true,b:true}},observed_at:new Date().toISOString(),
  catalog_fingerprint:'a'.repeat(64),attachment_catalog:{fingerprint:'b'.repeat(64)},
  warning_count:0,inventory_complete_for_absence:true,probes:{connectivity_requested:false,vm_requested:false},
  shares:[],attachments:[],...patch});
test('configuration rejects arbitrary URLs and duplicate endpoint or node',()=>{
  for(const nodes of [[{node:'a',host:'https://a/',port:9443}], [config.nodes[0],{...config.nodes[0],node:'b'}],
    [config.nodes[0],{...config.nodes[1],node:'a'}]]) assert.throws(()=>validateConfig({...config,nodes}));
});
test('identity, timestamp, probe scope, inventory and remote attachment checks',()=>{
  const good=result();
  assert.equal(validateResponse(good,'a','base'),good);
  for(const patch of [{node:'b'},{observed_at:'2000-01-01T00:00:00Z'},{probes:{vm_requested:true,connectivity_requested:false}},
    {warning_count:1},{shares:[{id:'x',observed:{id:'x',mount_state:'unknown',mounted:false}}]},
    {attachments:[{id:'x',observed:{id:'x',owner_node:'b',ownership:'remote',runtime:'matching'}}]}])
    assert.throws(()=>validateResponse(result('a',patch),'a','base'));
});
test('bounded fanout, single flight, no caching, no extended overlap',async()=>{
  let calls=0,active=0,peak=0;
  const c=new DemandCollector(config,async e=>{calls++; active++;peak=Math.max(peak,active);
    await new Promise(r=>setTimeout(r,15));active--;return result(e.node);},{concurrency:1});
  const a=c.collect(),b=c.collect();assert.equal(a,b);
  await assert.rejects(c.collect('extended'),{code:'busy'});
  assert.equal((await a).current_node_count,2);
  assert.equal(peak,1);assert.equal(calls,2);
  await c.collect();assert.equal(calls,4);
});
test('partial failure remains unknown, no synthetic absence',async()=>{
  const c=new DemandCollector(config,async e=>{if(e.node==='b')throw Object.assign(Error('private'),{code:'timeout'});return result();});
  const r=await c.collect(); assert.equal(r.expected_node_count,2);assert.equal(r.current_node_count,1);
  assert.equal(r.nodes[1].evidence,null);assert.equal(r.nodes[1].error,'timeout');
});
test('anchor failure, catalog mismatch, unconfigured roster member, no quorum',async()=>{
  let r=await new DemandCollector(config,async e=>{if(e.node==='a')throw Error();return result(e.node);}).collect();
  assert.equal(r.roster_verified,false);assert.equal(r.current_node_count,0);
  r=await new DemandCollector(config,async e=>result(e.node,e.node==='b'?{catalog_fingerprint:'c'.repeat(64)}:{})).collect();
  assert.equal(r.current_node_count,1);
  r=await new DemandCollector({anchor:'a',nodes:[config.nodes[0]]},async()=>result()).collect();
  assert.equal(r.nodes[1].error,'unconfigured');
  r=await new DemandCollector(config,async e=>result(e.node,{membership:{quorate:false,nodes:{a:true,b:true}}})).collect();
  assert.equal(r.roster_verified,false);
});
test('real HTTPS mTLS: client, wrong SAN/CA, bad HTTP, body cap, deadline',async()=>{
  const dir=mkdtempSync(join(tmpdir(),'pveshare-mtls-'));let server;
  const openssl=(...args)=>execFileSync('openssl',args,{cwd:dir,stdio:'ignore'});
  const read=name=>readFileSync(join(dir,name));
  try {
    for(const name of ['server-ca','client-ca','foreign'])
      openssl('req','-x509','-newkey','rsa:2048','-nodes','-days','1','-subj','/CN='+name,'-keyout',name+'.key','-out',name+'.crt');
    async function leaf(name,ca,usage,san) {
      const {writeFileSync}=await import('node:fs');
      writeFileSync(join(dir,'ext'),'basicConstraints=CA:FALSE\nextendedKeyUsage='+usage+'\nsubjectAltName='+san+'\n');
      openssl('req','-newkey','rsa:2048','-nodes','-subj','/CN='+name,'-keyout',name+'.key','-out',name+'.csr');
      openssl('x509','-req','-in',name+'.csr','-CA',ca+'.crt','-CAkey',ca+'.key','-CAcreateserial','-days','1','-extfile','ext','-out',name+'.crt');
    }
    await leaf('server','server-ca','serverAuth','IP:127.0.0.1');
    await leaf('client','client-ca','clientAuth','DNS:backend');
    await leaf('badclient','foreign','clientAuth','DNS:foreign');
    let behavior='ok';
    server=https.createServer({key:read('server.key'),cert:read('server.crt'),ca:read('client-ca.crt'),
      requestCert:true,rejectUnauthorized:true},(req,res)=>{
      if(behavior==='hang')return;
      res.writeHead(behavior==='busy'?429:200,{'content-type':'application/json'});
      res.end(behavior==='large'?' '.repeat(2048):JSON.stringify(result()));
    });
    await new Promise((resolve,reject)=>{server.once('error',reject);server.listen(0,'127.0.0.1',resolve);});
    const ep={node:'a',host:'127.0.0.1',port:server.address().port};
    const tls={ca:read('server-ca.crt'),cert:read('client.crt'),key:read('client.key')};
    assert.equal((await requestNode(ep,'base',tls)).node,'a');
    await assert.rejects(requestNode(ep,'base',{...tls,ca:read('foreign.crt')}),{code:'transport-rejected'});
    await assert.rejects(requestNode({...ep,host:'localhost'},'base',tls),{code:'transport-rejected'});
    await assert.rejects(requestNode(ep,'base',{...tls,cert:read('badclient.crt'),key:read('badclient.key')}),{code:'transport-rejected'});
    behavior='busy';await assert.rejects(requestNode(ep,'base',tls),{code:'busy'});
    behavior='large';await assert.rejects(requestNode(ep,'base',tls,{maxResponse:1024}),{code:'response-too-large'});
    behavior='hang';await assert.rejects(requestNode(ep,'base',tls,{timeoutMs:100}),{code:'timeout'});
  } finally {
    if(server){server.closeAllConnections();await new Promise(r=>server.close(r));}
    rmSync(dir,{recursive:true,force:true});
  }
});
