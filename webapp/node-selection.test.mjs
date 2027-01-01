import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';

test('checklist creation provisions only reachable selected nodes; edit preserves locked assignments',async()=>{
  const elements=new Map(),messages=[];
  class Element {
    constructor(){this.childNodes=[];this.listeners=new Map();this.value='';this.open=false;this.disabled=false;this.textContent='';}
    addEventListener(name,fn){this.listeners.set(name,fn);}
    emit(name){return this.listeners.get(name)?.({preventDefault(){}});}
    append(...children){this.childNodes.push(...children);}
    replaceChildren(){this.childNodes=[];}
    get options(){return this.childNodes;}
    setAttribute(k,v){this[k]=v;}
    querySelector(){return this.button??=new Element();}
    showModal(){this.open=true;}
    close(){this.open=false;this.emit('close');}
    focus(){}
    reset(){el('credential-username').value='';el('credential-password').value='';}
  }
  const el=id=>{if(!elements.has(id))elements.set(id,new Element());return elements.get(id);};
  const document={getElementById:el,createElement:()=>new Element(),createTextNode:s=>s,
    addEventListener(){},querySelectorAll:()=>[],hidden:true};
  const sid='a'.repeat(32);
  let rec={id:sid,revision:1,name:'work',server:'nas.invalid',distribution:'selected-nodes',
    nodes:{a:{mount_policy:'always'},b:{mount_policy:'always'},offline:{mount_policy:'always'}}};
  let active=false,guestFailure=false,attachmentFailure=false;
  const questionable=new Set();
  const ready=new Set(['a']);
  const fetch=async(path,opts)=>{
    assert.equal(path,'/api/v1/ops');
    const m=JSON.parse(opts.body);messages.push(m);
    // Match the real WebApp single-flight gate: a concurrent operation fails.
    if(active)return {ok:false,status:429,json:async()=>({error:'write-busy'})};
    active=true;
    await Promise.resolve();
    active=false;
    if(guestFailure&&m.command==='guest-catalog')return {ok:false,status:429,json:async()=>({error:'write-busy'})};
    if(m.command==='create-share')return {ok:true,json:async()=>({ok:true,share:rec})};
    if(m.command==='catalog')return {ok:true,json:async()=>({ok:true,shares:[rec]})};
    if(m.command==='guest-catalog')return {ok:true,json:async()=>({ok:true,guests:[{vmid:'111',node:'b',type:'vm',name:'test-vm'}]})};
    if(m.command==='resolve-guest')return {ok:true,json:async()=>({ok:true,guest:{vmid:m.vmid,node:'b',type:'vm',guest_instance:'e'.repeat(64)}})};
    if(m.command==='create-attachment')return attachmentFailure?{ok:false,status:409,json:async()=>({error:'request-rejected-or-conflict'})}:{ok:true,json:async()=>({ok:true,attachment:{id:m.attachment_id,type:'vm'}})};
    if(m.command==='credential-status')return {ok:true,json:async()=>({ok:true,credential:{readiness:questionable.has(m.node)?'unverified':ready.has(m.node)?'provisioned':'missing'}})};
    if(m.command==='provision-credentials'){ready.add(m.node);return {ok:true,json:async()=>({ok:true,credential:{readiness:'provisioned'}})};}
    if(m.command==='set-attachment-nodes')return {ok:true,json:async()=>({ok:true,attachment:{id:m.attachment_id,revision:m.expected_revision+1,allowed_nodes:m.nodes}})};
    if(m.command==='set-share-nodes'){rec={...rec,revision:rec.revision+1,nodes:Object.fromEntries(m.nodes.map(n=>[n,{mount_policy:'always'}]))};return {ok:true,json:async()=>({ok:true,share:rec})};}
    throw Error('unexpected command');
  };
  const data={mode:'clustered',roster_verified:true,nodes:[
    {node:'a',member_online:true,current:true,complete_for_absence:true,warning_count:0,shares:[{id:sid,name:'work',assignment:'assigned',desired_revision:1,registration:'present',credential_readiness:'provisioned'}]},
    {node:'b',member_online:true,current:true,complete_for_absence:true,warning_count:0,shares:[{id:sid,name:'work',assignment:'assigned',desired_revision:1,registration:'absent',credential_readiness:'missing'}]},
    {node:'c',member_online:true,current:true,complete_for_absence:true,warning_count:0,shares:[]},
    {node:'d',member_online:true,current:true,complete_for_absence:true,warning_count:0,shares:[]},
    {node:'e',member_online:true,current:true,complete_for_absence:true,warning_count:0,shares:[]},
    {node:'f',member_online:true,current:true,complete_for_absence:true,warning_count:0,shares:[]},
    {node:'offline',member_online:false,current:false,shares:null},
    {node:'not-member',member_online:null,current:false}
  ]};
  const context={document,fetch,window:{confirm:()=>true},crypto:{getRandomValues:a=>a.fill(170)},data};
  const src=readFileSync(new URL('./public/app.js',import.meta.url),'utf8');
  runInNewContext(src.replace(/initialize\(\);\s*$/,''),context);
  runInNewContext('last=data;clusterCatalog=true;clusterEffects=true;writeEnabled=true;renderCreateNodes(data)',context);
  const check=(box,name)=>el(box).childNodes.find(x=>x.childNodes[0]['aria-label']===name)?.childNodes[0];
  assert.equal(check('create-nodes','a').checked,true);
  assert.equal(check('create-nodes','not-member'),undefined);
  for(const n of ['b','offline']){const c=check('create-nodes',n);c.checked=true;c.emit('change');}
  // Refresh does not discard checklist choices.
  runInNewContext('renderCreateNodes(data)',context);
  assert.equal(check('create-nodes','offline').checked,true);
  el('create-name').value='work';el('create-server').value='nas.invalid';el('create-policy').value='always';
  await el('create-share').emit('submit');
  assert.deepEqual(messages[0],{command:'create-share',node:'a',nodes:['a','b','offline'],share_id:sid,name:'work',server:'nas.invalid',policy:'always',file_mode:'0666',dir_mode:'0777'});
  assert.equal(el('credential-dialog').open,true);
  assert.match(el('credential-target').textContent,/a, b/);
  assert.doesNotMatch(el('credential-target').textContent,/offline/);
  el('credential-username').value='fake-user';el('credential-password').value='fake-password';
  el('credential-form').emit('submit');
  await new Promise(r=>setImmediate(r));
  assert.deepEqual(messages.slice(1).map(m=>[m.command,m.node,m.expected_revision]),[
    ['provision-credentials','a',1],['provision-credentials','b',1]]);
  assert.equal(el('credential-password').value,'');
  assert.doesNotMatch(el('write-result').textContent,/fake-password/);
  // Edit uses actual catalog assignments, not the subset of online observations.
  context.showShareEdit(data.nodes[0],{id:sid,desired_revision:1,name:'work',server:'nas.invalid',
    registration:'present',credential_readiness:'provisioned',identity_matches:true},'clustered');
  await new Promise(r=>setImmediate(r));
  assert.equal(check('share-edit-nodes','a').checked,true);
  assert.equal(check('share-edit-nodes','a').disabled,true);
  assert.equal(check('share-edit-nodes','offline').checked,true);
  assert.equal(check('share-edit-nodes','offline').disabled,true);
  assert.equal(check('share-edit-nodes','b').disabled,false);
  const c=check('share-edit-nodes','c');c.checked=true;c.emit('change');
  await el('share-edit-nodes-save').emit('click');
  assert.deepEqual(messages.at(-1),{command:'set-share-nodes',node:'a',share_id:sid,expected_revision:1,nodes:['a','b','offline','c']});
  assert.equal(el('credential-dialog').open,true);
  assert.match(el('credential-target').textContent,/· c$/);
  el('credential-cancel').emit('click');
  guestFailure=true;
  await context.loadGuests();
  assert.match(el('attach-note').textContent,/write-busy/);
  runInNewContext('refreshAttachmentOptions(data)',context);
  assert.match(el('attach-note').textContent,/write-busy/);
  assert.equal(el('attach-submit').disabled,true);
  guestFailure=false;
  await context.loadGuests();
  assert.deepEqual(messages.slice(-2).map(m=>m.command),['guest-catalog','catalog']);
  assert.match(el('attach-vmid').options[1].textContent,/test-vm \(111\)/);
  assert.equal(el('refresh-guests').disabled,false,'guest refresh remains enabled before selection');
  assert.equal(el('attach-submit').disabled,true,'creation requires a selected guest');
  runInNewContext('refreshAttachmentOptions(data)',context);
  assert.equal(el('refresh-guests').disabled,false,'periodic refresh must not disable guest refresh');
  await el('refresh-guests').emit('click');
  assert.equal(el('refresh-guests').disabled,false,'guest refresh can be used repeatedly');
  el('attach-vmid').value='111';el('attach-vmid').emit('change');
  assert.equal(check('attach-nodes','b').checked,true);
  assert.equal(check('attach-nodes','b').disabled,true);
  const attachA=check('attach-nodes','a');attachA.checked=true;attachA.emit('change');
  for(const n of ['d','e','offline']){const checkbox=check('attach-nodes',n);checkbox.checked=true;checkbox.emit('change');}
  el('attach-share').value=sid;
  assert.equal(el('refresh-guests').disabled,false);
  assert.equal(el('attach-submit').disabled,false);
  el('attach-subdir').value='';el('attach-path').value='/mnt/media';
  const createStart=messages.length;
  await el('create-attachment').emit('submit');
  const calls=messages.slice(createStart);
  assert.deepEqual(calls.map(m=>m.command),['resolve-guest','catalog','set-share-nodes','create-attachment','credential-status','credential-status','credential-status','credential-status']);
  assert.deepEqual(calls[2],{command:'set-share-nodes',node:'b',share_id:sid,expected_revision:2,nodes:['a','b','offline','c','d','e']});
  assert.deepEqual(calls[3],{command:'create-attachment',node:'b',share_id:sid,attachment_id:sid,
    vmid:'111',guest_instance:'e'.repeat(64),nodes:['b','a','d','e','offline'],subdir:'',guest_path:'/mnt/media'});
  assert.deepEqual(calls.slice(4).map(m=>[m.node,m.expected_revision]),[['b',3],['a',3],['d',3],['e',3]]);
  assert.equal(el('credential-dialog').open,true);
  assert.match(el('credential-target').textContent,/· d, e$/);
  assert.match(el('write-result').textContent,/Unavailable\/disabled nodes: offline/);
  const provisionStart=messages.length;
  el('credential-username').value='fake-user';el('credential-password').value='fake-password';
  el('credential-form').emit('submit');
  await new Promise(r=>setImmediate(r));
  assert.deepEqual(messages.slice(provisionStart).map(m=>[m.command,m.node,m.expected_revision]),[
    ['provision-credentials','d',3],['provision-credentials','e',3]]);
  assert.equal(el('credential-password').value,'');
  assert.doesNotMatch(el('write-result').textContent,/fake-password/);

  // Editing can add another allowed node without removing existing assignments,
  // and only asks for the newly missing credential.
  await context.showAttachmentEdit(data.nodes[1],{id:sid,vmid:'111',share_id:sid,desired_revision:1,allowed_nodes:['a','b','d','e','offline']});
  const d=check('attachment-edit-nodes','d');d.checked=false;d.emit('change');
  const f=check('attachment-edit-nodes','f');f.checked=true;f.emit('change');
  const editStart=messages.length;
  await el('attachment-edit-form').emit('submit');
  const editCalls=messages.slice(editStart);
  assert.equal(editCalls[1].command,'set-share-nodes');
  assert.deepEqual(editCalls[1].nodes,['a','b','offline','c','d','e','f']);
  assert.equal(editCalls[2].command,'set-attachment-nodes');
  assert.deepEqual(editCalls[2].nodes,['a','b','e','offline','f']);
  assert.equal(el('credential-dialog').open,true);
  assert.match(el('credential-target').textContent,/· f$/);
  el('credential-cancel').emit('click');

  // Unknown/unverified credential bindings never enter the provision prompt.
  questionable.add('f');
  const status=await context.attachmentCredentials(data,rec,new Set(['a','f','offline']));
  assert.deepEqual(Array.from(status.missing),[]);
  assert.deepEqual(Array.from(status.review),['f']);
  assert.deepEqual(Array.from(status.unavailable),['offline']);

  // A failed attachment publication never rolls back a successful assignment.
  rec={...rec,nodes:{a:{mount_policy:'always'},b:{mount_policy:'always'}}};
  await context.loadGuests();
  el('attach-vmid').value='111';el('attach-vmid').emit('change');
  const newNode=check('attach-nodes','c');newNode.checked=true;newNode.emit('change');
  el('attach-share').value=sid;el('attach-path').value='/mnt/media';
  attachmentFailure=true;
  const failedStart=messages.length;
  await el('create-attachment').emit('submit');
  assert.deepEqual(messages.slice(failedStart).map(m=>m.command),['resolve-guest','catalog','set-share-nodes','create-attachment']);
  assert.match(el('write-result').textContent,/Share assignments added \(c\); attachment creation not confirmed/);
  assert.equal(el('credential-dialog').open,false);
  assert.ok(rec.nodes.c);
});
