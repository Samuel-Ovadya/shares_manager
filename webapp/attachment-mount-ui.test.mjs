import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';

test('explicit attach mounts Auto/Always first, respects Manual, and reports partial failure',async()=>{
  const elements=new Map(),calls=[];
  class Element{
    constructor(){this.childNodes=[];this.listeners=new Map();this.attributes={};this.textContent='';this.options=this.childNodes;this.value='';}
    replaceChildren(){this.childNodes.length=0;}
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
  const node={node:'node-a',current:true,shares:[share]};
  const attachment={id:aid,share_id:sid,vmid:'111',type:'lxc',owner_node:'node-a',registration:'present',
    desired_revision:7,configured:false,service_enabled:false,desired_attached:true,startup_enabled:false,allowed_nodes:['node-a']};
  let failMount=false,failAttach=false,powerState="stopped",answers=[];
  const context={document,window:{confirm:()=>answers.length?answers.shift():true},recordAction:async(base,command,action)=>{
    calls.push({action,...base});
    if(action==='share-mount'&&failMount)throw Error('share-mount failed · access-denied');
    if(action==='attachment-attach'&&failAttach)throw Error('attachment-attach blocked · attachment-preconditions-failed');
  },recordPolicy:async message=>{if(message.command==="attachment-power-state")return {power_state:powerState};calls.push({action:message.command,...message});return message.command==='delete-share'?{deleted_share_id:sid}:{attachment:{revision:8}};}};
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
  failAttach=false;calls.length=0;attachment.configured=true;attachment.service_enabled=true;attachment.startup_enabled=true;
  const remove=()=>context.attachmentActions(node,attachment,'standalone').childNodes.find(x=>x.textContent==='Remove attachment');
  await remove().emit('click');
  assert.deepEqual(calls.map(x=>x.action),['set-attachment-policy','attachment-disable-startup','attachment-detach','attachment-remove']);
  assert.equal(calls.at(-1).expected_revision,8);
  calls.length=0;attachment.configured=false;attachment.service_enabled=false;attachment.desired_attached=false;attachment.startup_enabled=false;
  await remove().emit('click');
  assert.deepEqual(calls.map(x=>x.action),['attachment-disable-startup','attachment-remove']);
  calls.length=0;share.service_enabled=false;share.mount_state='absent';node.attachments=[];
  const deleteShare=()=>context.shareActions(node,share,'standalone').childNodes.find(x=>x.textContent==='Delete share');
  await deleteShare().emit('click');
  assert.deepEqual(calls.map(x=>x.action),['share-remove','delete-share']);
  calls.length=0;share.mount_state='matching';
  await deleteShare().emit('click');
  assert.equal(calls.length,0);
  assert.match(el('write-result').textContent,/Unmount the share/);
  calls.length=0;share.mount_state='absent';node.attachments=[attachment];
  await deleteShare().emit('click');
  assert.equal(calls.length,0);
  assert.match(el('write-result').textContent,/Remove all attachments/);
  node.attachments=[];share.registration='absent';calls.length=0;
  await deleteShare().emit('click');
  assert.deepEqual(calls.map(x=>x.action),['delete-share']);
  // Approval is explicit; declining the shutdown can never enqueue the restart action.
  share.mount_state='matching';share.registration='present';attachment.type='vm';attachment.configured=false;attachment.desired_attached=false;
  powerState='running';calls.length=0;answers=[true];
  await attach().emit('click');
  assert.deepEqual(calls.map(x=>x.action),['set-attachment-policy','attachment-restart-attach']);
  calls.length=0;answers=[false,true];
  await attach().emit('click');
  assert.deepEqual(calls.map(x=>x.action),['set-attachment-policy','attachment-stage']);
  calls.length=0;answers=[false,false];
  await attach().emit('click');assert.deepEqual(calls,[]);
  calls.length=0;powerState='unknown';answers=[true];
  await attach().emit('click');assert.deepEqual(calls,[]);
  const commands=context.guestSetupCommands({...attachment,configured:true,mapping_matches:true,dirid:'sm'+aid.slice(0,12),guest_path:"/mnt/test's share"},share);
  assert.match(commands.manual,/mount -t virtiofs/);
  assert.ok(commands.manual.includes("test'\\''s share"));
  assert.ok(commands.desktop.includes('ln -sT --'));
  assert.equal(context.guestSetupCommands({...attachment,configured:true,mapping_matches:false},share),null);
  // Rendering after a manual unmount cannot trigger any mount.
  calls.length=0;attach();assert.equal(calls.length,0);
});
