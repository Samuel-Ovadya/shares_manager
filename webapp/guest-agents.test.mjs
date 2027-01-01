import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtempSync,readFileSync,rmSync,writeFileSync,mkdirSync,existsSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {createHash} from 'node:crypto';
import {execFileSync,spawnSync} from 'node:child_process';
import {runInNewContext} from 'node:vm';
import {fileURLToPath} from 'node:url';
import {createGuestAgents,createAgentServer,createGuestReadQueue} from './guest-agents.mjs';
const A='a'.repeat(32),B='b'.repeat(32);
const item=id=>({id,name:'work',tag:'sm'+id.slice(0,12),guest_path:'/mnt/work',device_state:'ready',revision:1});
test('enroll, scoped configuration, policies, revocation and separate listener',async t=>{
  const dir=mkdtempSync(join(tmpdir(),'pveshare-agent-test-'));t.after(()=>rmSync(dir,{recursive:true,force:true}));
  let now=10000;const calls=[];
  const path=join(dir,'agents.json'),writer={guestRead:async m=>{
    calls.push(m);
    const guest_instance=createHash('sha256').update(m.vmid).digest('hex');
    if(m.command==='resolve-guest')return {status:200,data:{ok:true,guest:{node:m.node,vmid:m.vmid,type:'vm',guest_instance}}};
    assert.ok(['guest-agent-config','guest-agent-catalog'].includes(m.command));
    return {status:200,data:{ok:true,vmid:m.vmid,guest_instance,attachments:[item(m.vmid==='102'?A:B)]}};
  }};
  const archive=join(dir,'agent.tar.gz');
  execFileSync('bash',[fileURLToPath(new URL('../deploy/build-guest-agent-bundle.sh',import.meta.url)),archive]);
  const bundle=readFileSync(archive);
  const expectedHash=createHash('sha256').update(bundle).digest('hex');
  const members=execFileSync('tar',['-tzf',archive],{encoding:'utf8'}).trim().split('\n').sort();
  assert.deepEqual(members,['agent.py','install.sh','pveshare-guest-agent.service','pveshare-guest-agent.timer','uninstall.sh']);
  const agents=createGuestAgents({path,endpoint:'https://agent.example.test',writer,bundle,clock:()=>now});
  const base={node:'pve1',vmid:'102'};
  const {token,bundle_sha256}=await agents.admin({...base,action:'enroll'});
  assert.equal(bundle_sha256,expectedHash);
  assert.equal((await agents.admin({...base,action:'inspect'})).bundle_sha256,expectedHash);
  assert.equal(token.length,64);assert.ok(!readFileSync(path,'utf8').includes(token));
  await agents.admin({...base,action:'set-policy',attachment_id:A,settings:{policy:'automatic',read_only:true,shortcut:false}});
  await assert.rejects(agents.admin({...base,action:'set-policy',attachment_id:B,settings:{policy:'automatic',read_only:false,shortcut:false}}));
  const other=await agents.admin({node:'pve1',vmid:'103',action:'enroll'});
  const cfg=await agents.configuration('Bearer '+token);
  assert.equal(cfg.vmid,'102');assert.equal(cfg.attachments[0].id,A);assert.equal(cfg.attachments[0].policy,'automatic');
  assert.equal((await agents.configuration('Bearer '+other.token)).attachments[0].id,B);
  await assert.rejects(agents.submit('Bearer '+token,{schema_version:1,attachments:[{id:B,state:'mounted'}]}));
  await agents.submit('Bearer '+token,{schema_version:1,attachments:[{id:A,state:'mounted'}]});
  const server=createAgentServer(agents);await new Promise(r=>server.listen(0,'127.0.0.1',r));t.after(()=>server.close());
  const url='http://127.0.0.1:'+server.address().port;
  assert.equal((await fetch(url+'/api/v1/ops',{method:'POST'})).status,404);
  assert.equal((await fetch(url+'/api/v1/agent/admin',{method:'POST'})).status,404);
  assert.equal((await fetch(url+'/api/v1/agent/config')).status,401);
  assert.equal((await fetch(url+'/api/v1/agent/install.tar.gz')).status,401);
  const download=await fetch(url+'/api/v1/agent/install.tar.gz',{headers:{Authorization:'Bearer '+token}});
  assert.equal(download.status,200);
  assert.equal(download.headers.get('content-type'),'application/gzip');
  assert.equal(download.headers.get('cache-control'),'no-store');
  assert.deepEqual(Buffer.from(await download.arrayBuffer()),bundle);
  assert.equal((await fetch(url+'/api/v1/agent/install.tar.gz',{method:'POST'})).status,405);
  assert.equal((await fetch(url+'/api/v1/agent/install.tar.gz?file=config')).status,404);
  assert.equal((await fetch(url+'/api/v1/agent/install.tar.gz',{headers:{Cookie:'session=1'}})).status,403);
  await agents.admin({...base,action:'revoke'});now+=6000;
  assert.equal((await fetch(url+'/api/v1/agent/config',{headers:{Authorization:'Bearer '+token}})).status,401);
  assert.equal((await fetch(url+'/api/v1/agent/install.tar.gz',{headers:{Authorization:'Bearer '+token}})).status,401);
  assert.ok(calls.every(c=>['resolve-guest','guest-agent-config','guest-agent-catalog'].includes(c.command)));
});

test('generated enrollment command downloads, verifies and installs without a checkout', t=>{
  const dir=mkdtempSync(join(tmpdir(),'pveshare-agent-ui-'));t.after(()=>rmSync(dir,{recursive:true,force:true}));
  const src=readFileSync(new URL('./public/app.js',import.meta.url),'utf8');
  const shellQuote=src.slice(src.indexOf('function shellQuote('),src.indexOf('\n',src.indexOf('function shellQuote(')));
  const commandFn=src.slice(src.indexOf('function guestAgentInstallCommand('),src.indexOf('async function refreshAgentDialog('));
  const command=runInNewContext(shellQuote+'\n'+commandFn+'\nguestAgentInstallCommand');
  const fixture=join(dir,'fixture');mkdirSync(fixture);
  writeFileSync(join(fixture,'install.sh'),'read -r token; test "$token" = "$EXPECTED_TOKEN"; printf "%s\\n" "$@" > "$MARKER"\n');
  const archive=join(dir,'fixture.tar.gz');
  execFileSync('tar',['-czf',archive,'-C',fixture,'install.sh']);
  const digest=createHash('sha256').update(readFileSync(archive)).digest('hex');
  const bin=join(dir,'bin');mkdirSync(bin);
  // Fake only network and sudo; execute the actual command with real tar/checksum
  // and a harmless fixture installer, never the real systemd installer.
  writeFileSync(join(bin,'sudo'),'#!/bin/sh\nexec "$@"\n',{mode:0o755});
  writeFileSync(join(bin,'curl'),'#!/bin/sh\nread -r header; test "$header" = "Authorization: Bearer $EXPECTED_TOKEN" || exit 1\ncp "$ARCHIVE" agent.tar.gz\n',{mode:0o755});
  const marker=join(dir,'installed'),env={...process.env,PATH:bin+':'+process.env.PATH,ARCHIVE:archive,MARKER:marker,EXPECTED_TOKEN:'a'.repeat(64)};
  const endpoint='https://agent.example.test:444';
  const generated=command(endpoint,'102',digest);
  assert.ok(generated.includes('/api/v1/agent/install.tar.gz'));
  assert.ok(!generated.includes('guest-agent/install.sh'));
  const run=cmd=>spawnSync('bash',['-c',cmd],{env,encoding:'utf8',input:env.EXPECTED_TOKEN+'\n'});
  const good=run(generated+" /mnt/work 'desktop user'");
  assert.equal(good.status,0,good.stderr);
  assert.equal(readFileSync(marker,'utf8'),endpoint+'\n102\n/mnt/work\ndesktop user\n');
  rmSync(marker);
  const bad=run(command(endpoint,'102','0'.repeat(64)));
  assert.notEqual(bad.status,0);
  assert.equal(existsSync(marker),false);
  assert.throws(()=>command(endpoint,'102','invalid'));
});


test('machine health is unauthenticated, exact and independent of agent concurrency',async t=>{
  let release;const pending=new Promise(r=>{release=r;});
  let started=0;
  const server=createAgentServer({configuration:async()=>{started++;await pending;return {ok:true};}});
  await new Promise(r=>server.listen(0,'127.0.0.1',r));
  t.after(()=>{release();server.closeAllConnections();server.close();});
  const url='http://127.0.0.1:'+server.address().port;
  const requests=Array.from({length:12},()=>fetch(url+'/api/v1/agent/config'));
  try{
    for(let i=0;i<100&&started<12;i++)await new Promise(r=>setTimeout(r,10));
    assert.equal(started,12);
    assert.equal((await fetch(url+'/api/v1/agent/config')).status,429);
    const health=await fetch(url+'/api/v1/health');
    assert.equal(health.status,200);
    assert.equal(health.headers.get('cache-control'),'no-store');
    assert.deepEqual(await health.json(),{ok:true});
    assert.equal(started,12);
    assert.equal((await fetch(url+'/api/v1/health?extra=1')).status,404);
    assert.equal((await fetch(url+'/api/v1/health',{method:'POST'})).status,405);
    assert.equal((await fetch(url+'/api/v1/ops',{method:'POST'})).status,404);
  }finally{release();await Promise.all(requests);}
});

test('bounded FIFO, expiry, cancellation, and no caching of results',async()=>{
  const queue=createGuestReadQueue({workers:1,backlog:2,waitMs:50});
  let release;const gate=new Promise(r=>{release=r;});
  const first=queue.run(()=>gate);
  const abort=new AbortController();
  const second=queue.run(()=>assert.fail('cancelled job ran'),abort.signal);
  const third=queue.run(()=>assert.fail('expired job ran'));
  const checkSecond=assert.rejects(second,/queue-expired/);
  const checkThird=assert.rejects(third,/queue-expired/);
  await assert.rejects(queue.run(()=>0),/queue-full/);
  abort.abort();await checkSecond;await checkThird;
  release();await first;
  assert.equal(await queue.run(()=>42),42);
});

test('configuration single flight; failed pulls allow retry; rotation invalidates in-flight snapshot',async t=>{
  const dir=mkdtempSync(join(tmpdir(),'pveshare-agent-queue-'));t.after(()=>rmSync(dir,{recursive:true,force:true}));
  const instance='e'.repeat(64),base={node:'pve1',vmid:'102'};
  let blocked=false,failNext=false,release;
  const writer={guestRead:async m=>{
    if(m.command==='resolve-guest')return {status:200,data:{ok:true,guest:{...base,type:'vm',guest_instance:instance}}};
    if(m.command==='guest-agent-config'){
      if(failNext){failNext=false;return {status:503,data:{ok:false}};}
      if(blocked)await new Promise(r=>{release=r;});
    }
    return {status:200,data:{ok:true,vmid:'102',guest_instance:instance,attachments:[item(A)]}};
  }};
  const agents=createGuestAgents({path:join(dir,'agents.json'),endpoint:'https://agent.example.test',writer,bundle:Buffer.from('test')});
  const {token}=await agents.admin({...base,action:'enroll'}),header='Bearer '+token;
  failNext=true;await assert.rejects(agents.configuration(header),/config-unavailable/);
  blocked=true;const pending=agents.configuration(header);
  await assert.rejects(agents.configuration(header),/in-progress/);
  for(let i=0;!release&&i<20;i++)await new Promise(r=>setTimeout(r,1));
  assert.ok(release);
  const rotated=await agents.admin({...base,action:'rotate'});
  release();await assert.rejects(pending,/unauthorized/);
  blocked=false;assert.equal((await agents.configuration('Bearer '+rotated.token)).vmid,'102');
  await assert.rejects(agents.configuration('Bearer '+rotated.token),/rate-limited/);
});
