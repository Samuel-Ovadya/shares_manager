import {test} from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {syncBuiltinESMExports} from 'node:module';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {execFileSync} from 'node:child_process';
import {createHash,sign,X509Certificate,randomBytes} from 'node:crypto';
import https from 'node:https';
import {loadPairedRegistry} from './paired-registry.mjs';
import {loadWriter} from './write-client.mjs';

const origin='https://machine.example.test';
const digest=x=>createHash('sha256').update(x).digest('hex');
function certificate(dir,name){
  const key=join(dir,name+'.key'),cert=join(dir,name+'.crt');
  execFileSync('openssl',['req','-x509','-newkey','rsa:2048','-nodes','-keyout',key,'-out',cert,'-days','2',
    '-subj','/CN=pveshare-node.invalid','-addext','subjectAltName=DNS:pveshare-node.invalid',
    '-addext','basicConstraints=critical,CA:FALSE'],{stdio:'ignore'});
  return {key:fs.readFileSync(key),certificate:fs.readFileSync(cert,'utf8'),token:randomBytes(32).toString('hex')};
}
function json(path,value,mode=0o600){fs.writeFileSync(path,JSON.stringify(value),{mode});}
const bearer=x=>'Bearer '+x;
test('paired registry verifies enrollment, address proof, rotation and revocation independently of dashboard polling',async t=>{
  const dir=fs.mkdtempSync(join(tmpdir(),'pveshare-paired-'));
  const config=join(dir,'config'),state=join(dir,'state');
  fs.mkdirSync(config,{mode:0o700});fs.mkdirSync(state,{mode:0o700});
  t.after(()=>fs.rmSync(dir,{recursive:true,force:true}));
  const anchor=certificate(dir,'anchor'),secondary=certificate(dir,'secondary'),next=certificate(dir,'replacement');
  json(join(config,'nodes.json'),{transport:'paired-https',enable_writes:true,anchor:'a',nodes:[{node:'a',host:'10.77.0.1',port:9080}]});
  json(join(config,'node-enrollment.json'),{schema_version:1,endpoint:origin,allowed_cidrs:['10.77.0.0/24']});
  json(join(config,'node-trust.json'),{schema_version:1,nodes:{a:{certificate:anchor.certificate,token:anchor.token}}});
  // Simulate root ownership solely for these fixture config files. Preserve
  // real modes, file type, link count and all state-file ownership checks.
  const stat=fs.fstatSync;
  t.mock.method(fs,'fstatSync',(fd,...rest)=>{
    const result=stat(fd,...rest);
    if(fs.readlinkSync('/proc/self/fd/'+fd).startsWith(config+'/'))result.uid=0;
    return result;
  });
  syncBuiltinESMExports();
  t.after(()=>{t.mock.restoreAll();syncBuiltinESMExports();});
  let quorum=true,match=true,reachable=true;
  const requestNode=async (endpoint,kind,id)=>{
    assert.equal(kind,'base');
    assert.ok(id.ca&&id.token);
    if(!reachable)throw Error('offline');
    return {node:endpoint.node,mode:'clustered',membership:{quorate:quorum,nodes:{a:true,b:true}},
      catalog_fingerprint:match||endpoint.node==='a'?'same':'other',attachment_catalog:{fingerprint:'same'}};
  };
  const registry=loadPairedRegistry(config,state,{requestNode});
  const invite=()=>registry.admin({action:'invite',node:'b',host:'10.77.0.2'});
  const redeem=(ticket,identity=secondary)=>registry.redeem(bearer(ticket.token),
    {node:'b',host:'10.77.0.2',port:9080,certificate:identity.certificate,token:identity.token});
  assert.equal(registry.getGuestTarget('b'),null);
  assert.equal(registry.getConfig().nodes.length,1);
  quorum=false;await assert.rejects(invite(),/node-not-in-current-quorate-roster/);quorum=true;
  await assert.rejects(registry.admin({action:'invite',node:'b',host:'10.78.0.2'}),/enrollment-target-not-allowed/);
  let ticket=await invite();
  match=false;await assert.rejects(redeem(ticket),/node-cluster-evidence-mismatch/);match=true;
  await assert.rejects(redeem(ticket),/invalid-invitation/);
  ticket=await invite();await redeem(ticket);
  await assert.rejects(redeem(ticket),/invalid-invitation/);
  assert.equal(registry.status('b').state,'enrolled');
  // No collect() ever called: browser write gate stays closed, guest read
  // obtains pinned endpoint; root broker must still validate scope and owner.
  assert.equal(registry.getConfig().nodes.length,1);
  assert.equal(registry.getGuestTarget('b').identity.token,secondary.token);
  const proof=registry.addressChallenge({node:'b'});
  const host='10.77.0.3';
  const signed=['pveshare-node-address-v1',origin,'b',host,proof.nonce,''].join('\n');
  const address={node:'b',host,nonce:proof.nonce,signature:sign('sha256',Buffer.from(signed),anchor.key).toString('hex')};
  await assert.rejects(registry.announceAddress(address),/invalid-address-proof/);
  address.signature=sign('sha256',Buffer.from(signed),secondary.key).toString('hex');
  await registry.announceAddress(address);
  await assert.rejects(registry.announceAddress(address),/invalid-address-proof/);
  assert.equal(registry.getGuestTarget('b').endpoint.host,host);
  const rotation=await registry.admin({action:'rotate',node:'b'});
  const payload=['pveshare-node-rotation-v1',origin,'b',rotation.token,digest(next.certificate),digest(next.token),''].join('\n');
  const stage={node:'b',certificate:next.certificate,token:next.token,signature:sign('sha256',Buffer.from(payload),anchor.key).toString('hex')};
  await assert.rejects(registry.stageRotation(bearer(rotation.token),stage),/invalid-rotation-proof/);
  stage.signature=sign('sha256',Buffer.from(payload),secondary.key).toString('hex');
  await registry.stageRotation(bearer(rotation.token),stage);
  assert.equal(registry.getGuestTarget('b').identity.token,secondary.token);
  reachable=false;await assert.rejects(registry.commitRotation(bearer(rotation.token),{node:'b'}),/replacement-node-identity-unverified/);reachable=true;
  await registry.commitRotation(bearer(rotation.token),{node:'b'});
  assert.equal(registry.getGuestTarget('b').identity.token,next.token);
  const reloaded=loadPairedRegistry(config,state,{requestNode});
  assert.equal(reloaded.getGuestTarget('b').identity.token,next.token);
  await assert.rejects(registry.admin({action:'revoke',node:'a'}),/not-managed-enrollment/);
  await registry.admin({action:'revoke',node:'b'});
  assert.equal(registry.getGuestTarget('b'),null);
  assert.equal(registry.status('b').state,'revoked');
  ticket=await invite();
  await assert.rejects(redeem(ticket),/retired-node-identity/);
});

test('guest read uses pinned TLS target without dashboard evidence and rejects in-flight revocation',async t=>{
  const dir=fs.mkdtempSync(join(tmpdir(),'pveshare-guest-target-'));
  t.after(()=>fs.rmSync(dir,{recursive:true,force:true}));
  const node=certificate(dir,'node');
  let target, revoke=false, calls=0, writeCalls=0;
  const server=https.createServer({key:node.key,cert:node.certificate},(req,res)=>{
    calls++;
    assert.equal(req.headers.authorization,bearer(node.token));
    assert.equal(req.url,'/api/v1/guest-read');
    req.resume();req.on('end',()=>{
      if(revoke)target=null;
      res.writeHead(200,{'Content-Type':'application/json'});res.end('{"ok":true}');
    });
  });
  await new Promise(r=>server.listen(0,'127.0.0.1',r));
  t.after(()=>{server.closeAllConnections();return new Promise(r=>server.close(r));});
  const endpoint={node:'b',host:'127.0.0.1',port:server.address().port};
  const id={ca:node.certificate,fingerprint:new X509Certificate(node.certificate).fingerprint256,token:node.token};
  target={endpoint,identity:id};
  json(join(dir,'nodes.json'),{transport:'paired-https',enable_writes:true,enable_cluster_catalog:true,anchor:'a',
    write_origins:['https://admin.example.test'],nodes:[{node:'a',host:'10.77.0.1',port:9080}]});
  const writer=loadWriter(dir,()=>{writeCalls++;return {nodes:[]};},()=>id,()=>target);
  const m={command:'guest-agent-config',node:'b',vmid:'102'};
  assert.equal((await writer.guestRead(m)).status,200);
  assert.equal(writeCalls,0);
  await assert.rejects(writer.request({command:'catalog',node:'b'}),/invalid-target-node/);
  await assert.rejects(writer.guestRead({...m,command:'enqueue'}),/invalid-guest-read/);
  assert.equal(calls,1);
  target={endpoint,identity:{...id,fingerprint:'00:'.repeat(31)+'00'}};
  await assert.rejects(writer.guestRead(m),/guest-read-unavailable/);
  assert.equal(calls,1);
  target={endpoint,identity:id};
  revoke=true;
  await assert.rejects(writer.guestRead(m),/guest-read-unavailable/);
  await assert.rejects(writer.guestRead(m),/invalid-target-node/);
  assert.equal(calls,2);
});
