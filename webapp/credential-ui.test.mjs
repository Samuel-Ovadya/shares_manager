import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';

// Exercise the real browser script's credential event handlers with a small
// DOM double. Full browser rendering is tested on the deployed WebApp.
test('credential action opens, cancels, clears fields and sends exactly one node-targeted request',async()=>{
  const nodes=new Map(),messages=[];
  class Element{
    constructor(){this.listeners=new Map();this.childNodes=[];this.value='';this.textContent='';this.open=false;this.attributes={};}
    addEventListener(name,fn){this.listeners.set(name,fn);}
    emit(name){return this.listeners.get(name)?.({preventDefault(){}});}
    append(child){this.childNodes.push(child);}
    replaceChildren(){this.childNodes=[];}
    get options(){return this.childNodes;}
    setAttribute(k,v){this.attributes[k]=v;}
    focus(){}
    showModal(){this.open=true;}
    close(){this.open=false;this.emit('close');}
    reset(){el('credential-username').value='';el('credential-password').value='';}
  }
  const el=id=>{if(!nodes.has(id))nodes.set(id,new Element());return nodes.get(id);};
  const document={getElementById:el,createElement:()=>new Element(),addEventListener(){},
    querySelectorAll:()=>[],hidden:true};
  const src=readFileSync(new URL('./public/app.js',import.meta.url),'utf8');
  // Disable the unrelated initialization request only; all handlers are real.
  assert.match(src,/initialize\(\);\s*$/);
  const context={document,fetch:async(path,opts)=>{
    assert.equal(path,'/api/v1/ops');
    assert.equal(el('credential-password').value,'');
    assert.equal(el('credential-dialog').open,false);
    messages.push(JSON.parse(opts.body));
    return {ok:true,json:async()=>({ok:true,credential:{readiness:'provisioned',changed:true}})};
  }};
  runInNewContext(src.replace(/initialize\(\);\s*$/,''),context);
  const n={node:'test-node',current:true};
  const s={id:'a'.repeat(32),name:'test-share',desired_revision:2,assignment:'assigned',
    registration:'absent',credential_readiness:'missing',mount_policy:'on-demand'};
  const make=()=>context.shareActions(n,s,'standalone');
  const action=make().childNodes.find(x=>x.textContent==='Provision credentials');
  assert.ok(action);
  action.emit('click');
  assert.equal(el('credential-dialog').open,true);
  assert.match(el('credential-target').textContent,/test-share · test-node/);
  el('credential-password').value='cancelled-secret';
  el('credential-cancel').emit('click');
  assert.equal(el('credential-dialog').open,false);
  assert.equal(el('credential-password').value,'');
  assert.equal(messages.length,0);
  action.emit('click');
  el('credential-username').value='test-user';
  el('credential-password').value='test-secret';
  el('credential-form').emit('submit');
  await new Promise(r=>setImmediate(r));
  assert.deepEqual(messages,[{command:'provision-credentials',node:'test-node',share_id:s.id,
    expected_revision:2,username:'test-user',password:'test-secret'}]);
  assert.equal(el('credential-username').value,'');
  assert.equal(el('credential-password').value,'');
  assert.match(el('write-result').textContent,/Credentials provisioned/);
  s.credential_readiness='provisioned';
  assert.ok(make().childNodes.some(x=>x.textContent.startsWith('Automatic registration pending')));
  assert.ok(!make().childNodes.some(x=>x.textContent==='Register'));
  s.registration='present';s.identity_matches=true;s.mount_state='matching';
  const mountControl=()=>make().childNodes.find(x=>x.attributes['aria-label']?.startsWith('Mount'));
  assert.equal(mountControl().attributes['aria-checked'],'true');
  s.mount_state='absent'; // new node observation after external unmount
  assert.equal(mountControl().attributes['aria-checked'],'false');
  assert.equal(messages.length,1); // rendering never remounts
  s.mount_state='unknown';
  assert.equal(mountControl().disabled,true);
  const a={id:'b'.repeat(32),owner_node:n.node,registration:'present',desired_revision:1,
    configured:true,service_enabled:true,desired_attached:true,startup_enabled:true};
  const attach=()=>context.attachmentActions(n,a,'standalone').childNodes.find(x=>x.attributes['aria-label']?.startsWith('Attach'));
  assert.equal(attach().attributes['aria-checked'],'true');
  a.configured=false; // external device detach, desired state unchanged
  assert.equal(attach().attributes['aria-checked'],'false');
  assert.equal(messages.length,1);
  s.registration='absent';
  s.credential_readiness='unverified';
  assert.ok(!make().childNodes.some(x=>x.textContent==='Provision credentials'));
  s.credential_readiness='missing';
  assert.ok(!context.shareActions({...n,current:false},s,'standalone').childNodes.length);
  assert.ok(!context.shareActions(n,s,'clustered').childNodes.length);
});
