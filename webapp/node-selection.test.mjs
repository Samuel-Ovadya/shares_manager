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
  let active=false,guestFailure=false;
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
    if(m.command==='resolve-guest')return {ok:true,json:async()=>({ok:true,guest:{vmid:m.vmid,node:'b',type:'vm'}})};
    if(m.command==='create-attachment')return {ok:true,json:async()=>({ok:true,attachment:{id:m.attachment_id,type:'vm'}})};
    if(m.command==='provision-credentials')return {ok:true,json:async()=>({ok:true,credential:{readiness:'provisioned'}})};
    if(m.command==='set-share-nodes'){rec={...rec,revision:rec.revision+1,nodes:Object.fromEntries(m.nodes.map(n=>[n,{mount_policy:'always'}]))};return {ok:true,json:async()=>({ok:true,share:rec})};}
    throw Error('unexpected command');
  };
  const data={mode:'clustered',roster_verified:true,nodes:[
    {node:'a',member_online:true,current:true,complete_for_absence:true,warning_count:0,shares:[{id:sid,name:'work',assignment:'assigned',desired_revision:1,registration:'present',credential_readiness:'provisioned'}]},
    {node:'b',member_online:true,current:true,complete_for_absence:true,warning_count:0,shares:[{id:sid,name:'work',assignment:'assigned',desired_revision:1,registration:'absent',credential_readiness:'missing'}]},
    {node:'c',member_online:true,current:true,complete_for_absence:true,warning_count:0,shares:[]},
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
  assert.deepEqual(messages[0],{command:'create-share',node:'a',nodes:['a','b','offline'],share_id:sid,name:'work',server:'nas.invalid',policy:'always'});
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
  el('attach-share').value=sid;
  assert.equal(el('refresh-guests').disabled,false);
  assert.equal(el('attach-submit').disabled,false);
  el('attach-subdir').value='';el('attach-path').value='/mnt/media';
  el('create-attachment').emit('submit');
  await new Promise(r=>setImmediate(r));
  assert.deepEqual(messages.at(-2),{command:'resolve-guest',node:'a',vmid:'111'});
  assert.deepEqual(messages.at(-1),{command:'create-attachment',node:'b',share_id:sid,attachment_id:sid,
    vmid:'111',nodes:['b','a'],subdir:'',guest_path:'/mnt/media'});

});
