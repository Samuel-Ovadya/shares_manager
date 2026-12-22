import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';

test('explicit attach mounts Auto/Always first, respects Manual, and reports partial failure',async()=>{
  const elements=new Map(),calls=[];
  class Element{
    constructor(){this.childNodes=[];this.listeners=new Map();this.attributes={};this.textContent='';}
    append(...children){this.childNodes.push(...children);}
    addEventListener(name,fn){this.listeners.set(name,fn);}
    setAttribute(k,v){this.attributes[k]=v;}
    emit(name){return this.listeners.get(name)?.();}
  }
  const el=id=>{if(!elements.has(id))elements.set(id,new Element());return elements.get(id);};
  const document={getElementById:el,createElement:()=>new Element(),addEventListener(){},querySelectorAll:()=>[],hidden:true};
  const sid='a'.repeat(32),aid='b'.repeat(32);
  const share={id:sid,name:'docker',registration:'present',identity_matches:true,assignment:'assigned',
    desired_revision:5,mount_state:'absent',mount_policy:'on-demand'};
  const node={node:'myEnv',current:true,shares:[share]};
  const attachment={id:aid,share_id:sid,vmid:'111',type:'lxc',owner_node:'myEnv',registration:'present',
    desired_revision:7,configured:false,service_enabled:false,desired_attached:true,startup_enabled:false,allowed_nodes:['myEnv']};
  let failMount=false,failAttach=false;
  const context={document,window:{confirm:()=>true},recordAction:async(base,command,action)=>{
    calls.push({action,...base});
    if(action==='share-mount'&&failMount)throw Error('share-mount failed · access-denied');
    if(action==='attachment-attach'&&failAttach)throw Error('attachment-attach blocked · attachment-preconditions-failed');
  },recordPolicy:async message=>{calls.push({action:message.command,...message});return {attachment:{revision:8}};}};
  const src=readFileSync(new URL('./public/app.js',import.meta.url),'utf8');
  runInNewContext(src.replace(/initialize\(\);\s*$/,''),context);
  runInNewContext('executeAction=recordAction;operation=recordPolicy;',context);
  const attach=()=>context.attachmentActions(node,attachment,'standalone').childNodes.find(x=>x.attributes['aria-label']==='Attach');
  assert.equal(calls.length,0);
  for(const policy of ['on-demand','always']){
    share.mount_policy=policy;calls.length=0;
    await attach().emit('click');
    assert.deepEqual(calls.map(x=>x.action),['share-mount','set-attachment-policy','attachment-attach']);
    assert.equal(calls[0].expected_revision,5);
    assert.equal(calls[2].expected_revision,8);
  }
  share.mount_policy='manual';calls.length=0;
  await attach().emit('click');
  assert.equal(calls.length,0);
  assert.match(el('write-result').textContent,/Manual policy; mount it first/);
  share.mount_state='matching';
  await attach().emit('click');
  assert.deepEqual(calls.map(x=>x.action),['set-attachment-policy','attachment-attach']);
  share.mount_state='unknown';share.mount_policy='on-demand';calls.length=0;
  await attach().emit('click');
  assert.equal(calls.length,0);
  assert.match(el('write-result').textContent,/mount state is not verified/);
  share.mount_state='absent';failMount=true;
  await attach().emit('click');
  assert.deepEqual(calls.map(x=>x.action),['share-mount']);
  assert.match(el('write-result').textContent,/access-denied/);
  failMount=false;failAttach=true;calls.length=0;
  await attach().emit('click');
  assert.deepEqual(calls.map(x=>x.action),['share-mount','set-attachment-policy','attachment-attach']);
  assert.match(el('write-result').textContent,/Required share mounted; attachment not confirmed/);
  // Rendering after a manual unmount cannot trigger any mount.
  calls.length=0;attach();assert.equal(calls.length,0);
});
