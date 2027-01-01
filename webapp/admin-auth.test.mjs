import {test} from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {syncBuiltinESMExports} from 'node:module';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {randomBytes,pbkdf2Sync} from 'node:crypto';
import {createApp,loadAdminAuth} from './server.mjs';
import {createAgentServer} from './guest-agents.mjs';

test('admin session, origin gate, password change, logout and machine isolation',async t=>{
  const dir=fs.mkdtempSync(join(tmpdir(),'pveshare-auth-'));
  const config=join(dir,'config'),state=join(dir,'state');
  fs.mkdirSync(config,{mode:0o700});fs.mkdirSync(state,{mode:0o700});
  t.after(()=>fs.rmSync(dir,{recursive:true,force:true}));
  const origin='https://admin.example.test';
  const password=randomBytes(20).toString('hex'),next=randomBytes(20).toString('hex');
  const salt=randomBytes(16);
  fs.writeFileSync(join(config,'admin-auth.enabled'),'1\n',{mode:0o600});
  fs.writeFileSync(join(config,'nodes.json'),JSON.stringify({write_origins:[origin]}),{mode:0o600});
  fs.writeFileSync(join(state,'admin-password.json'),JSON.stringify({schema_version:2,salt:salt.toString('hex'),
    hash:pbkdf2Sync(password,salt,600000,32,'sha256').toString('hex')}),{mode:0o600});
  const stat=fs.fstatSync;
  t.mock.method(fs,'fstatSync',(fd,...rest)=>{
    const result=stat(fd,...rest);
    if(fs.readlinkSync('/proc/self/fd/'+fd).startsWith(config+'/'))result.uid=0;
    return result;
  });
  syncBuiltinESMExports();t.after(()=>{t.mock.restoreAll();syncBuiltinESMExports();});
  const auth=loadAdminAuth(config,state);
  let adminCalls=0;
  const writer={allowsOrigin:s=>s===origin};
  const app=createApp({adminAuth:auth,writer,enrollment:{admin:async()=>{adminCalls++;return {ok:true};}}});
  const machine=createAgentServer(null,{redeem:async()=>{throw Error('never reached');}});
  const listen=s=>new Promise(r=>s.listen(0,'127.0.0.1',r));
  await listen(app);await listen(machine);
  t.after(async()=>{for(const s of [app,machine]){s.closeAllConnections();await new Promise(r=>s.close(r));}});
  const url='http://127.0.0.1:'+app.address().port;
  const post=(route,body,headers={})=>fetch(url+route,{method:'POST',headers:{'Content-Type':'application/json',
    Origin:origin,'X-PVEShare-UI':'1',...headers},body:JSON.stringify(body)});
  const login=p=>post('/api/v1/auth/login',{password:p});
  const action='/api/v1/nodes/enrollment/admin';
  assert.equal((await fetch(url+'/api/v1/health')).status,200);
  assert.equal((await post(action,{})).status,401);
  assert.equal((await post('/api/v1/auth/login',{password},{Origin:'https://wrong.example.test'})).status,403);
  assert.equal((await login('wrong-password-example')).status,401);
  let response=await login(password);assert.equal(response.status,200);
  let cookie=response.headers.get('set-cookie');
  assert.match(cookie,/HttpOnly/);assert.match(cookie,/SameSite=Strict/);assert.match(cookie,/; Secure/);
  cookie=cookie.split(';')[0];
  assert.equal((await post(action,{}, {Cookie:cookie,Origin:'https://wrong.example.test'})).status,403);
  assert.equal((await post(action,{}, {Cookie:cookie})).status,200);
  assert.equal(adminCalls,1);
  assert.equal((await fetch('http://127.0.0.1:'+machine.address().port+'/api/v1/nodes/enrollment/redeem',
    {method:'POST',headers:{Cookie:cookie,'Content-Type':'application/json'},body:'{}'})).status,403);
  assert.equal((await post('/api/v1/auth/change',{current_password:password,new_password:next},{Cookie:cookie})).status,200);
  assert.equal((await post(action,{}, {Cookie:cookie})).status,401);
  assert.equal((await login(password)).status,401);
  response=await login(next);assert.equal(response.status,200);
  cookie=response.headers.get('set-cookie').split(';')[0];
  assert.equal((await post('/api/v1/auth/logout',{}, {Cookie:cookie})).status,200);
  assert.equal((await post(action,{}, {Cookie:cookie})).status,401);
  fs.unlinkSync(join(config,'admin-auth.enabled'));
  assert.throws(()=>loadAdminAuth(config,state),/admin-auth-marker-missing/);
});
