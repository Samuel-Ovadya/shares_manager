import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';

const src=readFileSync(new URL('./public/app.js',import.meta.url),'utf8');
const section=(a,b)=>src.slice(src.indexOf(a),src.indexOf(b));
const id='a'.repeat(32);
const ok=(extra={})=>Response.json({ok:true,enrolled:true,requires_rotation:false,
  attachments:[{id}],settings:{},endpoint:'https://agent.example.test',bundle_sha256:'a'.repeat(64),...extra});
const gateway=()=>new Response('Bad Gateway',{status:502});
function harness(responses){
  const fields=new Map(),calls=[];
  const el=id=>{if(!fields.has(id))fields.set(id,{});return fields.get(id);};
  const ctx={el,set:(id,value)=>{el(id).textContent=value;},agentTarget:{node:'test',vmid:'102',id},
    agentBusy:false,guestAgentInstallCommand:()=> 'installer',time:()=> 'time',
    sleep:async()=>{},managementFetch:async(url,options)=>{
      calls.push({url,body:JSON.parse(options.body)});assert.ok(responses.length,'unexpected replay');return responses.shift();
    }};
  runInNewContext(
    section('async function managementResult(', 'const sleep=')+
    section('async function agentAdmin(', 'function guestAgentInstallCommand(')+
    section('function disableAgentActions(', 'for(const [id,action] of') ,ctx);
  return {ctx,el,calls};
}
test('transient proxy failure retries only inspection and verified policy becomes editable',async()=>{
  const {ctx,el,calls}=harness([gateway(),ok()]);
  await ctx.inspectAgentDialog();
  assert.equal(calls.length,2);
  assert.ok(calls.every(c=>c.body.action==='inspect'));
  assert.equal(el('agent-save').disabled,false);
  assert.equal(el('agent-refresh').disabled,false);
});
test('persistent proxy failure is readable and keeps actions disabled until refresh',async()=>{
  const {ctx,el,calls}=harness([gateway(),gateway(),ok()]);
  await ctx.inspectAgentDialog();
  assert.equal(calls.length,2);
  assert.match(el('agent-note').textContent,/HTTP 502/);
  assert.equal(el('agent-save').disabled,true);
  assert.equal(el('agent-refresh').disabled,false);
  await ctx.inspectAgentDialog();
  assert.equal(el('agent-save').disabled,false);
});
test('unbound enrollment or missing attachment never enables saving',async()=>{
  for(const response of [ok({requires_rotation:true}),ok({enrolled:false}),ok({attachments:[]})]){
    const {ctx,el}=harness([response]);
    await ctx.inspectAgentDialog();
    assert.equal(el('agent-save').disabled,true);
    assert.equal(el('agent-policy').disabled,true);
  }
});
test('a failed policy write and failed operation are never replayed',async()=>{
  const {ctx,el,calls}=harness([ok(),gateway(),gateway()]);
  await ctx.inspectAgentDialog();
  await ctx.agentChange('set-policy');
  assert.equal(calls.length,2);
  assert.equal(calls[1].body.action,'set-policy');
  assert.match(el('agent-note').textContent,/uncertain.*HTTP 502/);
  assert.equal(el('agent-save').disabled,true);
  await assert.rejects(ctx.operation({command:'enqueue'}),/HTTP 502/);
  assert.equal(calls.length,3);
});
