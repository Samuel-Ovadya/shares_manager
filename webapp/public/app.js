'use strict';
const el=id=>document.getElementById(id);
async function managementFetch(url,options){
  const r=await fetch(url,options);
  if(r.status===401){location.reload();throw Error('Sign-in required');}
  return r;
}
const label=x=>x==null?'Unknown':String(x);
let nodeEnrollmentEnabled=false,nodeEnrollmentTarget=null,nodeEnrollmentBusy=false;
let guestAgentEnabled=false,agentTarget=null,agentBusy=false;
let pending=false, timer=null, configured=false, last=null, writeEnabled=false, clusterCatalog=false, clusterEffects=false, writeBusy=false, credentialTarget=null, refreshAgain=false, shareEditTarget=null,createSelected=null,credentialNodes=null,attachSelected=null,guestInventory=null,guestShares=[],guestLoading=false,guestLoadError=null,attachmentEditTarget=null;
function set(id,value){el(id).textContent=value;}
function pill(text,kind='neutral'){const s=document.createElement('span');s.className='pill '+kind;s.textContent=text;return s;}
function boolean(v,yes,no){return v===true?pill(yes,'good'):v===false?pill(no,'neutral'):pill('Unknown','neutral');}
function rows(id,data,width,empty) {
  const body=el(id);body.replaceChildren();
  if(!data.length){const tr=body.insertRow();const td=tr.insertCell();td.colSpan=width;td.className='empty';td.textContent=empty;return;}
  for(const line of data){const tr=body.insertRow();for(const v of line){const td=tr.insertCell();if(v instanceof Node)td.append(v);else td.textContent=label(v);}}
}
function time(s){return s?new Date(s).toLocaleString():'Unknown';}
function state(s,current){if(!current)return pill('Unverified','warn');return pill(label(s),s==='matching'?'good':s==='conflict'?'bad':'neutral');}
function clear(message){
  last=null;if(writeEnabled){el('create-share').querySelector('button').disabled=true;el('attach-submit').disabled=true;}['node-count','share-count','mount-count','attachment-count'].forEach(x=>set(x,'—'));
  set('node-detail','Membership unverified');set('timestamp','No current observations');set('mode','No verified live inventory');
  rows('node-rows',[],nodeEnrollmentEnabled?6:5,message);rows('share-rows',[],writeEnabled?7:6,message);rows('attachment-rows',[],writeEnabled?9:8,message);
}
function memberNodes(data){
  if(!data?.roster_verified||!(data.mode==='standalone'||data.mode==='clustered'&&clusterCatalog))return [];
  return (data.nodes??[]).filter(n=>typeof n.member_online==='boolean');
}
function routeNode(data,selected){
  const members=memberNodes(data).filter(n=>n.current);
  return members.find(n=>selected.has(n.node))??members[0]??null;
}
function nodeChecklist(container,members,selected,onChange,locked=new Set()){
  container.replaceChildren();
  const byName=new Map(members.map(n=>[n.node,n]));
  const names=[...new Set([...byName.keys(),...selected])].sort();
  for(const name of names){
    const n=byName.get(name),label=document.createElement('label'),input=document.createElement('input');
    input.type='checkbox';input.checked=selected.has(name);input.disabled=locked.has(name);
    input.setAttribute('aria-label',name);
    input.addEventListener('change',()=>{
      if(input.checked)selected.add(name);else selected.delete(name);
      onChange();
    });
    label.append(input,document.createTextNode(name+(n?.current?'':n?' (unavailable)':' (not in verified roster)')));
    container.append(label);
  }
}
function validSelection(data,selected){
  const known=new Set(memberNodes(data).map(n=>n.node));
  return selected.size>0&&[...selected].every(n=>known.has(n))&&!!routeNode(data,selected);
}
function renderCreateNodes(data){
  const members=memberNodes(data);
  if(createSelected===null&&members.some(n=>n.current))createSelected=new Set([members.find(n=>n.current).node]);
  const selected=createSelected??new Set();
  const sync=()=>{el('create-share').querySelector('button').disabled=writeBusy||!validSelection(data,selected);};
  nodeChecklist(el('create-nodes'),members,selected,sync);
  sync();
}
function provisionableNodes(data,names){
  if(!(data?.mode==='standalone'||clusterEffects))return [];
  const wanted=new Set(names);
  return memberNodes(data).filter(n=>n.current&&wanted.has(n.node)).map(n=>n.node);
}
function render(data){
  last=data;
  const nodes=data.nodes??[],current=nodes.filter(n=>n.current),known=data.roster_verified;
  const complete=known&&data.current_node_count===data.expected_node_count&&current.every(n=>n.complete_for_absence===true);
  const shares=current.flatMap(n=>(n.shares??[]).filter(s=>s.registration==='present'));
  const attachments=current.flatMap(n=>(n.attachments??[]).filter(a=>a.ownership==='local'));
  if(writeEnabled)renderCreateNodes(data);
  if(writeEnabled){refreshAttachmentOptions(data);if(guestInventory===null&&!guestLoading)loadGuests();}
  set('mode',data.mode?data.mode+' · '+(data.kind==='extended'?'connectivity observation':'base observation'):'Membership unknown');
  set('node-count',known?data.current_node_count+' / '+data.expected_node_count:'—');
  set('node-detail',known?'Verified roster':'Membership unverified');
  set('share-count',current.length?(complete?'':'≥ ')+shares.length:'—');
  set('mount-count',current.length?(complete?'':'≥ ')+shares.filter(s=>s.mount_state==='matching').length:'—');
  set('attachment-count',current.length?(complete?'':'≥ ')+attachments.length:'—');
  set('timestamp','Snapshot '+time(data.generated_at));
  rows('node-rows',nodes.map(n=>[n.node,boolean(n.member_online,'Online','Offline'),n.current?pill('Current','good'):pill(n.error??'Unverified','warn'),time(n.observed_at),n.warning_count,...(nodeEnrollmentEnabled?[nodeEnrollmentActions(n,data)]:[])]),nodeEnrollmentEnabled?6:5,'No node evidence.');
  for(const filter of ['share-node-filter','attachment-node-filter']){
    if(el(filter))options(el(filter),[['','All nodes'],...nodes.map(n=>[n.node,n.node])]);
  }
  const shareNodes=nodes.filter(n=>!el('share-node-filter').value||n.node===el('share-node-filter').value);
  const attachmentNodes=nodes.filter(n=>!el('attachment-node-filter').value||n.node===el('attachment-node-filter').value);
  rows('share-rows',shareNodes.flatMap(n=>(n.shares??[]).map(s=>[s.name??s.id,n.node,s.mount_point,state(s.mount_state,n.current),n.current?boolean(s.service_enabled,'Enabled','Disabled'):pill('Unverified','warn'),n.current?boolean(s.nas_reachable,'Reachable','Unreachable'):pill('Unverified','warn'),...(writeEnabled?[shareActions(n,s,data.mode)]:[])])),writeEnabled?7:6,'No reported shares; absence is not established for unavailable nodes.');
  rows('attachment-rows',attachmentNodes.flatMap(n=>(n.attachments??[]).filter(a=>a.ownership!=='remote').map(a=>[guestLabel(a.vmid),a.owner_node??n.node,a.share_id,a.guest_path,n.current?(a.pending===true?pill('Pending restart','warn'):boolean(a.configured,'Yes','No')):pill('Unverified','warn'),state(a.runtime,n.current),n.current?boolean(a.desired_attached,'Attached','Detached'):pill('Unverified','warn'),n.current?label(a.service_enabled===null?'Unknown':a.service_enabled?'Enabled':'Disabled')+' / desired '+label(a.startup_enabled===null?'Unknown':a.startup_enabled?'Enabled':'Disabled'):'Unverified',...(writeEnabled?[attachmentActions(n,a,data.mode)]:[])])),writeEnabled?9:8,'No reported owner-local attachments.');
  set('notice',complete?'Current node inventory.': 'Partial or unverified inventory. Missing evidence is not absence.');
  el('notice').className='notice '+(complete?'ok':'warn');
}
function schedule(){
  clearTimeout(timer);timer=null;
  if(configured&&!document.hidden)timer=setTimeout(()=>refresh(false),10000);
}
async function refresh(extended=false){
  if(pending){refreshAgain=true;return;}
  pending=true;clearTimeout(timer);el('refresh').disabled=true;el('extended').disabled=true;
  set('notice',extended?'Checking node connectivity…':'Requesting fresh observations…');
  try{
    const res=await managementFetch('/api/v1/dashboard'+(extended?'?extended=true':''),{headers:{'X-PVEShare-UI':'1'},cache:'no-store'});
    const data=await res.json();
    if(!res.ok){if(data.error==='node-source-not-configured')configured=false;throw Error(data.error??'unavailable');}
    configured=true;render(data);
  }catch(e){
    clear('No current evidence.');
    set('notice',e.message==='node-source-not-configured'?'WebApp ready. No node source configured yet.':'Observation unavailable. Refresh to retry.');
    el('notice').className='notice warn';
  }finally{pending=false;el('refresh').disabled=false;el('extended').disabled=!configured;if(refreshAgain){refreshAgain=false;refresh(false);}else schedule();}
}
el('refresh').addEventListener('click',()=>{refresh(false);if(writeEnabled)loadGuests();});
el('extended').addEventListener('click',()=>refresh(true));
for(const id of ['share-node-filter','attachment-node-filter'])el(id).addEventListener('change',()=>{if(last)render(last);});
document.addEventListener('visibilitychange',()=>{if(document.hidden){clearTimeout(timer);timer=null;}else if(configured)refresh(false);});
async function managementResult(response,fallback){
  let result;
  try{result=await response.json();}
  catch{throw Error(fallback+' (HTTP '+response.status+'). Inspect current state before retrying.');}
  if(!response.ok||result?.ok!==true)throw Error(typeof result?.error==='string'?result.error:fallback+' (HTTP '+response.status+')');
  return result;
}
async function operation(message){
  const response=await managementFetch('/api/v1/ops',{method:'POST',headers:{'X-PVEShare-UI':'1','Content-Type':'application/json'},body:JSON.stringify(message),cache:'no-store'});
  return managementResult(response,'Operation unavailable or uncertain');
}
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
async function awaitOperation(node,id){
  for(let i=0;i<150&&!document.hidden;i++){
    const {operation:rec}=await operation({command:'get-operation',node,operation_id:id});
    const state=rec.state;
    set('write-result',id+' · '+state.status+(state.result_code?' · '+state.result_code:''));
    if(!['queued','running'].includes(state.status))return rec;
    await sleep(2000);
  }
  throw Error('Operation still pending or view hidden. Inspect operation '+id+' before retrying.');
}
async function approved(node,prepared,confirm=true){
  const r=prepared.request;
  const startup=r.approval?.snapshot?.state;
  const removal=r.operation_type==='share-remove'?'\nRemoves local registration and associated local credentials after dependency checks; keeps the desired catalog definition.':'';
  const detail=startup?'\nStartup: '+startup.current_startup+' → '+startup.desired_startup+'\nMount stays unchanged.':'';
  if(confirm&&!window.confirm('Submit '+r.operation_type+' for '+(r.scope.attachment_id??r.scope.share_id)+' on '+node+'?'+detail+removal))return null;
  const {operation:rec}=await operation({command:'enqueue',node,request:r,approval_digest:prepared.approval_digest});
  return awaitOperation(node,rec.request.operation_id);
}
async function writeFlow(fn){
  if(writeBusy)return;writeBusy=true;
  document.querySelectorAll('#create-share button,#create-attachment button,.share-actions button,.share-actions select').forEach(b=>b.disabled=true);
  try{await fn();}catch(e){set('write-result',e.message+' — refresh and inspect before retrying.');}
  finally{writeBusy=false;if(!document.hidden){refresh(false);if(guestInventory!==null)await loadGuests();}}
}
function showCredentialDialog(n,s,update=false,nodes=null){
  if(writeBusy||el('credential-dialog').open)return;
  credentialTarget={node:n.node,share_id:s.id,expected_revision:s.desired_revision};
  credentialNodes=update?[n.node]:(nodes??[n.node]);
  el('credential-form').reset();
  set('credential-target',(s.name??s.id)+' · '+credentialNodes.join(', '));
  set('credential-heading',update?'Change SMB credentials':'Provision SMB credentials');
  set('credential-submit',update?'Save credentials':'Provision credentials');
  el('credential-submit').disabled=update;
  if(update){
    const target=credentialTarget;
    operation({command:'credential-status',...target}).then(r=>{
      if(credentialTarget!==target)return;
      if(!r.credential?.update_token)throw Error('Existing credential binding requires local review');
      target.update_token=r.credential.update_token;
      el('credential-submit').disabled=false;
    }).catch(e=>{if(credentialTarget===target)set('credential-target',e.message);});
  }
  el('credential-dialog').showModal();
  el('credential-username').focus();
}
el('credential-cancel').addEventListener('click',()=>el('credential-dialog').close());
el('credential-dialog').addEventListener('close',()=>{
  el('credential-form').reset();
  credentialTarget=null;credentialNodes=null;
});
el('credential-form').addEventListener('submit',e=>{
  e.preventDefault();
  if(!credentialTarget||writeBusy)return;
  const target=credentialTarget,targets=[...(credentialNodes??[target.node])];
  const username=el('credential-username').value,password=el('credential-password').value;
  // Clear the DOM immediately; the secret is only used for this one request.
  el('credential-form').reset();
  el('credential-dialog').close();
  writeFlow(async()=>{
    const succeeded=[],failed=[];
    for(const node of targets){
      set('write-result','Submitting credentials on '+node+'…');
      try{
        const r=await operation({command:target.update_token?'update-credentials':'provision-credentials',...target,node,username,password});
        if(r.credential?.readiness!=='provisioned')throw Error('Credential provisioning unverified');
        succeeded.push(node);
      }catch{failed.push(node);}
    }
    set('write-result','Credentials '+(target.update_token?'updated':'provisioned')+
      (succeeded.length?' on '+succeeded.join(', '):' on no nodes')+
      (target.update_token?' — takes effect on the next mount.':' — automatic registration pending on successful nodes.')+
      (failed.length?' Failed or uncertain: '+failed.join(', ')+'. Inspect each node before retrying.':''));

  });
});
function showShareEdit(n,s,mode){
  shareEditTarget={n,s,mode};
  const canEdit=mode==='standalone'&&s.registration==='absent'&&s.credential_readiness==='missing';
  set('share-edit-target',(s.name??s.id)+' · '+n.node);
  el('share-edit-name').value=s.name??'';
  el('share-edit-server').value=s.server??'';
  el('share-edit-name').readOnly=!canEdit;el('share-edit-server').readOnly=!canEdit;
  el('share-edit-save').disabled=!canEdit;
  el('share-edit-credentials').disabled=!(mode==='standalone'||clusterEffects)
    || !(s.registration==='present'&&s.identity_matches===true||s.registration==='absent'&&s.credential_readiness==='missing');
  set('share-edit-note',canEdit?'Endpoint edits require no local credentials, mounts or attachments.':
    mode==='clustered'?'Endpoint editing requires verified decommission on every assigned node; not enabled on clusters yet.':
    'Detach/remove attachments, unmount, disable startup and remove local registration before editing the endpoint.');
  for(const id of ['share-edit-file-mode','share-edit-dir-mode','share-edit-modes-save'])el(id).disabled=true;
  el('share-edit-file-mode').value='';el('share-edit-dir-mode').value='';
  set('share-edit-mode-note','Loading desired permissions…');
  el('share-edit-nodes').replaceChildren();
  set('share-edit-node-note','Loading current assignments…');
  el('share-edit-nodes-save').disabled=true;
  const target=shareEditTarget;
  el('share-edit-dialog').showModal();
  operation({command:'catalog',node:n.node}).then(r=>{
    if(shareEditTarget!==target)return;
    const record=r.shares.find(x=>x.id===s.id);
    if(!record||record.revision!==s.desired_revision)throw Error('Share changed; refresh and reopen Edit');
    const members=memberNodes(last);
    const selected=new Set(record.distribution==='selected-nodes'?Object.keys(record.nodes):members.map(x=>x.node));
    el('share-edit-file-mode').value=record.file_mode??'';
    el('share-edit-dir-mode').value=record.dir_mode??'';
    for(const id of ['share-edit-file-mode','share-edit-dir-mode','share-edit-modes-save'])el(id).disabled=false;
    set('share-edit-mode-note',record.file_mode?'Saved modes apply on next mount; live mounts unchanged.':'Using local registration modes. Enter both values to select an explicit global policy.');
    target.record=record;target.selection=selected;target.original=new Set(selected);
    const locked=new Set();
    if(record.distribution!=='selected-nodes'||mode==='standalone'||!clusterEffects){
      for(const name of selected)locked.add(name);
    }else{
      for(const name of selected){
        const member=members.find(x=>x.node===name);
        const row=member?.shares?.find(x=>x.id===s.id);
        if(!member?.current||member.complete_for_absence!==true||member.warning_count!==0||
           row?.registration!=='absent'||row.credential_readiness!=='missing')locked.add(name);
      }
    }
    const sync=()=>{
      const changed=selected.size!==target.original.size||[...selected].some(x=>!target.original.has(x));
      el('share-edit-nodes-save').disabled=record.distribution!=='selected-nodes'||!changed||!validSelection(last,selected);
    };
    nodeChecklist(el('share-edit-nodes'),members,selected,sync,locked);
    set('share-edit-node-note',record.distribution==='all-eligible-nodes'?'Global distribution is not editable with this checklist.':
      mode==='standalone'?'Standalone: the local node is required.':
      'New assignments inherit the default policy. To deselect a node, first detach/remove its attachments, unmount, disable startup and remove local registration. Unavailable and registered nodes are locked.');
    sync();
  }).catch(e=>{if(shareEditTarget===target)set('share-edit-node-note',e.message);});
}
el('share-edit-cancel').addEventListener('click',()=>el('share-edit-dialog').close());
el('share-edit-dialog').addEventListener('close',()=>{shareEditTarget=null;});
el('share-edit-credentials').addEventListener('click',()=>{
  if(!shareEditTarget)return;
  const {n,s}=shareEditTarget;
  el('share-edit-dialog').close();
  showCredentialDialog(n,s,s.registration==='present');
});
el('share-edit-nodes-save').addEventListener('click',async()=>{
  if(!shareEditTarget?.record||el('share-edit-nodes-save').disabled||writeBusy)return;
  const {n,s,record,selection,original}=shareEditTarget;
  const desired=new Set(selection),added=[...desired].filter(x=>!original.has(x)),removed=[...original].filter(x=>!desired.has(x));
  const route=routeNode(last,desired);
  if(!validSelection(last,desired)||!route)return;
  if(!window.confirm('Update assigned nodes? Add: '+(added.join(', ')||'none')+'; remove: '+(removed.join(', ')||'none')+'. No automatic unmount or detach.'))return;
  const available=provisionableNodes(last,added);
  el('share-edit-dialog').close();
  let provision=null;
  await writeFlow(async()=>{
    let revision=record.revision,done=[];
    try{
      if(added.length){
        const r=await operation({command:'set-share-nodes',node:route.node,share_id:s.id,expected_revision:revision,nodes:[...new Set([...original,...added])]});
        revision=r.share.revision;done.push('added '+added.join(', '));
      }
      for(const node of removed){
        const r=await operation({command:'deassign-share-node',node,share_id:s.id,expected_revision:revision});
        revision=r.share.revision;done.push('removed '+node);
      }
      set('write-result','Assignments saved. New nodes register after credential provisioning.');
      if(available.length)provision={...s,desired_revision:revision};
    }catch(e){throw Error('Assignment update '+(done.length?'partially saved ('+done.join('; ')+')':'not confirmed')+': '+e.message);}
  });
  if(provision)showCredentialDialog({node:available[0]},provision,false,available);
});
function validMode(value){return typeof value==='string'&&/^0[0-7]{3}$/.test(value);}
el('share-edit-modes-save').addEventListener('click',async()=>{
  if(writeBusy||!shareEditTarget?.record)return;
  const {n,s,record}=shareEditTarget;
  const file_mode=el('share-edit-file-mode').value,dir_mode=el('share-edit-dir-mode').value;
  if(!validMode(file_mode)||!validMode(dir_mode)){set('share-edit-mode-note','Enter both four-digit octal modes (e.g. 0666 and 0777).');return;}
  if(!window.confirm('Save permissions for the next mount? Existing mounts and guests will remain unchanged.'))return;
  el('share-edit-dialog').close();
  await writeFlow(async()=>{
    await operation({command:'set-share-modes',node:n.node,share_id:s.id,expected_revision:record.revision,file_mode,dir_mode});
    set('write-result','Permissions saved. Applies on the next mount; no remount was performed.');
  });
});
el('share-edit-form').addEventListener('submit',e=>{
  e.preventDefault();
  if(!shareEditTarget||el('share-edit-save').disabled)return;
  const {n,s}=shareEditTarget;
  const name=el('share-edit-name').value,server=el('share-edit-server').value;
  el('share-edit-dialog').close();
  writeFlow(async()=>{
    if(!window.confirm('Change the decommissioned share endpoint? No mount or credential changes.'))return;
    await operation({command:'edit-share',node:n.node,share_id:s.id,expected_revision:s.desired_revision,name,server});
    set('write-result','Endpoint updated. Provision credentials to register the new endpoint.');
  });
});
function liveSwitch(wrap,caption,observed,enabled,fn){
  const button=document.createElement('button');
  button.className='live-switch secondary';
  button.setAttribute('role','switch');
  button.setAttribute('aria-checked',observed===true?'true':'false');
  button.setAttribute('aria-label',caption+(observed===null?' (unknown)':''));
  button.textContent=caption+': '+(observed===null?'Unknown':observed?'On':'Off');
  button.disabled=writeBusy||observed===null||!enabled;
  button.addEventListener('click',()=>writeFlow(()=>fn(!observed)));
  wrap.append(button);
  return button;
}
function small(wrap,message){const p=document.createElement('small');p.textContent=message;wrap.append(p);}
function statusOkay(rec){
  if(!rec||rec.state.status!=='succeeded')throw Error(
    (rec?.request?.operation_type??'Operation')+' '+(rec?.state?.status??'not confirmed')+
    (rec?.state?.result_code?' · '+rec.state.result_code:''));
  return rec;
}
async function executeAction(base,command,action){
  return statusOkay(await approved(base.node,await operation({...base,command,action}),false));
}
async function reconcileStartup(base){
  const preview=statusOkay(await approved(base.node,await operation({...base,command:'prepare-preview'}),false));
  const apply=await operation({...base,command:'prepare-startup-apply',preview_id:preview.request.operation_id});
  return statusOkay(await approved(base.node,apply,false));
}
async function inspectRegistration(base,command,action){
  const r=await operation({command:'list-operations',node:base.node});
  const key=base.attachment_id?'attachment_id':'share_id';
  const prior=[...r.operations].sort((a,b)=>String(b.state.updated_at).localeCompare(String(a.state.updated_at))).find(x=>x.request.operation_type===action&&x.request.scope[key]===base[key]);
  if(!prior){set('write-result','No registration attempt yet. The watcher will check eligibility.');return;}
  set('write-result','Registration '+prior.state.status+' · '+(prior.state.result_code??'pending'));
  if(['blocked','failed','expired','cancelled','succeeded'].includes(prior.state.status)&&
     window.confirm('Retry registration after reviewing the failure?'))await executeAction(base,command,action);
}
function shareActions(n,s,mode){
  const wrap=document.createElement('div');wrap.className='share-actions';
  if(!n.current||!Number.isInteger(s.desired_revision)||!(mode==='standalone'||(mode==='clustered'&&clusterCatalog))){wrap.textContent='Unavailable';return wrap;}
  const make=(caption,fn,direct=false)=>{const b=document.createElement('button');b.className='secondary';b.textContent=caption;b.disabled=writeBusy;b.addEventListener('click',()=>direct?fn():writeFlow(fn));wrap.append(b);};
  const base={node:n.node,share_id:s.id,expected_revision:s.desired_revision};
  const effects=mode==='standalone'||clusterEffects;
  if(s.assignment!=='assigned'){
    if(mode==='clustered'&&s.assignment==='unassigned')make('Edit nodes',()=>showShareEdit(n,s,mode),true);
    if(!wrap.childNodes.length)wrap.textContent='Unavailable';
    return wrap;
  }
  if(effects&&s.registration==='absent'){
    if(s.credential_readiness==='provisioned'){small(wrap,'Automatic registration pending');make('Inspect registration',()=>inspectRegistration(base,'prepare-action','share-register'));}
    else if(s.credential_readiness==='missing')make('Provision credentials',()=>showCredentialDialog(n,s),true);
    else small(wrap,'Credential state requires local review');
  }
  const verified=s.registration==='present'&&s.identity_matches===true;
  const mount=verified?(s.mount_state==='matching'?true:s.mount_state==='absent'?false:null):null;
  liveSwitch(wrap,'Mount',mount,effects&&verified,async enabled=>{
    if(!window.confirm((enabled?'Mount ':'Unmount ')+(s.name??s.id)+' on '+n.node+'?'))return;
    await executeAction(base,'prepare-action',enabled?'share-mount':'share-unmount');
  });
  const policy=document.createElement('select');
  policy.setAttribute('aria-label','Mount policy');
  options(policy,[['always','Always'],['manual','Manual'],['on-demand','Auto']]);
  policy.value=s.mount_policy??'';
  policy.disabled=writeBusy||!s.mount_policy;
  policy.addEventListener('change',()=>{
    const next=policy.value;policy.value=s.mount_policy;
    if(next===s.mount_policy)return;
    writeFlow(async()=>{
      if(!window.confirm('Change mount policy to '+next+' on '+n.node+'? Active mount stays unchanged.'))return;
      const r=await operation({...base,command:'set-policy',policy:next});
      if(effects&&verified)await reconcileStartup({...base,expected_revision:r.share.revision});
      else set('write-result','Desired policy saved; startup will reconcile after registration.');
    });
  });
  wrap.append(policy);
  make('Edit',()=>showShareEdit(n,s,mode),true);
  if(effects&&verified){

    if(s.service_enabled!==(s.mount_policy==='always'))make('Retry startup policy',async()=>{
      if(window.confirm('Apply the current startup policy without changing the active mount?'))await reconcileStartup(base);
    });
    if(mount===false&&s.service_enabled===false)make('Remove local registration',async()=>approved(n.node,await operation({...base,command:'prepare-action',action:'share-remove'})));
  }
  if(effects)make('Delete share',async()=>{
    if(!window.confirm('Permanently delete the share definition for '+(s.name??s.id)+'? Local registration and credentials will be removed if present. NAS files will not be deleted.'))return;
    if(mode==='clustered'){
      const catalog=await operation({node:n.node,command:'catalog'});
      const record=catalog.shares.find(r=>r.id===s.id);
      if(!record||record.revision!==s.desired_revision||record.distribution!=='selected-nodes'||Object.keys(record.nodes).length!==1||!Object.hasOwn(record.nodes,n.node))
        throw Error('Decommission and deassign other assigned nodes first; all-eligible deletion is not supported');
    }
    if((last?.nodes??[n]).some(peer=>(peer.attachments??[]).some(a=>a.share_id===s.id)))
      throw Error('Remove all attachments referencing this share first');
    if(!verified&&s.registration!=='absent')throw Error('Share registration is unverified');
    if(verified&&(mount!==false||s.service_enabled!==false))
      throw Error('Unmount the share and disable startup (Manual or Auto policy) first');
    if(verified)await executeAction(base,'prepare-action','share-remove');
    try{
      const r=await operation({...base,command:'delete-share'});
      if(r.deleted_share_id!==s.id)throw Error('Deletion not confirmed');
      set('write-result','Share definition deleted');
    }catch(e){
      if(verified)throw Error('Local registration removed; share definition deletion not confirmed: '+e.message);
      throw e;
    }
  });
  return wrap;
}
function options(select,items){
  const old=select.value;select.replaceChildren();
  for(const [id,name] of items){const o=document.createElement('option');o.value=id;o.textContent=name;select.append(o);}
  if([...select.options].some(o=>o.value===old))select.value=old;
}
function guestLabel(vmid){
  const g=guestInventory?.find(g=>g.vmid===String(vmid));
  return g?.name?g.name+' ('+vmid+')':String(vmid??'Unknown');
}
function shareCovers(share,nodes){
  return !!share&&[...nodes].every(n=>share.distribution==='all-eligible-nodes'||Object.hasOwn(share.nodes??{},n));
}
// Attachment placement uses two existing revision-checked publications.
// Assignment comes first; if the attachment fails, retain the added assignments
// (never tear down a possibly shared resource as an automatic rollback).
async function ensureAttachmentShare(node,shareId,selected){
  const result=await operation({command:'catalog',node});
  let share=result.shares.find(s=>s.id===shareId);
  if(!share)throw Error('Share definition no longer exists');
  if(shareCovers(share,selected))return {share,added:[]};
  if(share.distribution!=='selected-nodes')throw Error('Unsupported share distribution');
  const added=[...selected].filter(n=>!Object.hasOwn(share.nodes,n));
  const merged=[...new Set([...Object.keys(share.nodes),...selected])];
  const r=await operation({command:'set-share-nodes',node,share_id:share.id,expected_revision:share.revision,nodes:merged});
  share=r.share;
  if(!shareCovers(share,selected))throw Error('Share assignment outcome unverified');
  return {share,added};
}
async function attachmentCredentials(data,share,selected){
  const available=new Set(provisionableNodes(data,selected));
  const missing=[],review=[],unavailable=[];
  for(const node of selected){
    if(!available.has(node)){unavailable.push(node);continue;}
    try{
      const r=await operation({command:'credential-status',node,share_id:share.id,expected_revision:share.revision});
      // Never automatically rotate or adopt a credential that already exists.
      if(r.credential?.readiness==='missing')missing.push(node);
      else if(r.credential?.readiness!=='provisioned')review.push(node);
    }catch{review.push(node);}
  }
  return {share,missing,review,unavailable};
}
function reportAttachmentCredentials(result,message){
  const {missing,review,unavailable}=result;
  set('write-result',message+
    (missing.length?' Credentials required on '+missing.join(', ')+'.':'')+
    (review.length?' Credential status requires review on '+review.join(', ')+'.':'')+
    (unavailable.length?' Unavailable/disabled nodes: '+unavailable.join(', ')+'. Provision when reachable.':'')+
    (!missing.length&&!review.length&&!unavailable.length?' Credentials already provisioned.':'')+
    ' Registration is automatic.');
}
function promptAttachmentCredentials(result){
  if(result?.missing.length)showCredentialDialog({node:result.missing[0]},
    {id:result.share.id,name:result.share.name,desired_revision:result.share.revision},false,result.missing);
}
async function loadGuests(){
  const route=routeNode(last,new Set());
  if(guestLoading||el('credential-dialog').open)return;
  if(!route){guestLoadError='No verified node available. Refresh the dashboard and retry.';refreshAttachmentOptions(last);return;}
  if(writeBusy){guestLoadError='Another operation is running. Retry after it completes.';refreshAttachmentOptions(last);return;}
  guestLoading=true;guestLoadError=null;el('refresh-guests').disabled=true;
  refreshAttachmentOptions(last);
  try{
    // Both the WebApp and the private node API deliberately reject overlapping
    // operation requests. Read the two catalogs sequentially.
    const guests=await operation({command:'guest-catalog',node:route.node});
    const catalog=await operation({command:'catalog',node:route.node});
    if(!Array.isArray(guests.guests)||!Array.isArray(catalog.shares))
      throw Error('invalid-catalog-response');
    const before=guestInventory?.find(g=>g.vmid===el('attach-vmid').value);
    guestInventory=guests.guests;guestShares=catalog.shares;
    options(el('attach-vmid'),[['','Select a guest'],...guestInventory.map(g=>[g.vmid,(g.name||'Guest')+' ('+g.vmid+') · '+g.node])]);
    const after=guestInventory.find(g=>g.vmid===el('attach-vmid').value);
    if(after?.node!==before?.node)attachSelected=after?new Set([...(attachSelected??[]),after.node]):null;
  }catch(e){
    guestInventory=[];guestShares=[];attachSelected=null;
    options(el('attach-vmid'),[['','Select a guest']]);
    guestLoadError='Guest inventory unavailable ('+e.message+'). Refresh guests to retry.';
  }finally{guestLoading=false;el('refresh-guests').disabled=false;refreshAttachmentOptions(last);}
}
el('refresh-guests').addEventListener('click',()=>loadGuests());
el('attach-vmid').addEventListener('change',()=>{
  const guest=guestInventory?.find(g=>g.vmid===el('attach-vmid').value);
  attachSelected=guest?new Set([guest.node]):null;
  refreshAttachmentOptions(last);
});
function refreshAttachmentOptions(data){
  el('refresh-guests').disabled=guestLoading||writeBusy;
  const members=memberNodes(data),guest=guestInventory?.find(g=>g.vmid===el('attach-vmid').value);
  if(guest&&!attachSelected)attachSelected=new Set([guest.node]);
  const selected=attachSelected??new Set();
  const sync=()=>{
    const owner=members.find(n=>n.node===guest?.node&&n.current);
    const shares=guest?guestShares:[];
    options(el('attach-share'),shares.map(s=>[s.id,s.name??s.id]));
    el('attach-submit').disabled=writeBusy||guestLoading||!!guestLoadError||!owner||!validSelection(data,selected)||!shares.length;
    set('attach-note',guestLoading?'Loading guest inventory…':guestLoadError??(guestInventory?.length===0?'No guests found on verified nodes.':!guest?'Select a guest first.':!owner?'Current owner unavailable.':!shares.length?'Create a share definition first.':'Missing share assignments are added automatically. You will be prompted once for missing SMB credentials.'));
  };
  nodeChecklist(el('attach-nodes'),guest?members:[],selected,sync,new Set(guest?[guest.node]:[]));
  sync();
}
async function showAttachmentEdit(n,a){
  if(writeBusy)return;
  const target={node:n.node,attachment_id:a.id,expected_revision:a.desired_revision};
  attachmentEditTarget=null;
  const result=await operation({command:'catalog',node:n.node});
  const share=result.shares.find(s=>s.id===a.share_id);
  const selected=new Set(a.allowed_nodes??[n.node]);selected.add(n.node);
  const sync=()=>{
    el('attachment-edit-save').disabled=!validSelection(last,selected)||!share||!memberNodes(last).some(m=>m.node===n.node&&m.current);
    set('attachment-edit-note','Current owner is required. Missing share assignments are added automatically; missing credentials are requested once.');
  };
  attachmentEditTarget={target,selected,shareId:a.share_id};
  set('attachment-edit-target',guestLabel(a.vmid)+' · '+n.node);
  nodeChecklist(el('attachment-edit-nodes'),memberNodes(last),selected,sync,new Set([n.node]));
  sync();el('attachment-edit-dialog').showModal();
}
el('attachment-edit-cancel').addEventListener('click',()=>el('attachment-edit-dialog').close());
el('attachment-edit-form').addEventListener('submit',async e=>{e.preventDefault();const edit=attachmentEditTarget;
  if(!edit||el('attachment-edit-save').disabled||writeBusy||guestLoading)return;
  const data=last,selected=new Set(edit.selected);
  if(!window.confirm('Save allowed nodes? Missing share assignments will be added; existing assignments will be retained.'))return;
  let credentials=null;
  await writeFlow(async()=>{
    const {share,added}=await ensureAttachmentShare(edit.target.node,edit.shareId,selected);
    try{
      await operation({...edit.target,command:'set-attachment-nodes',nodes:[...selected]});
    }catch(e){throw Error((added.length?'Share assignments added ('+added.join(', ')+'); attachment update not confirmed: ':'Attachment update not confirmed: ')+e.message);}
    el('attachment-edit-dialog').close();
    credentials=await attachmentCredentials(data,share,selected);
    reportAttachmentCredentials(credentials,'Allowed attachment nodes updated.');
  });
  promptAttachmentCredentials(credentials);
});
async function ensureAttachmentMount(n,a){
  // Only invoked by an explicit Attach click, never a polling/repair path.
  const share=n.shares?.find(s=>s.id===a.share_id);
  if(!n.current||a.owner_node!==n.node||!share||share.assignment!=='assigned'||
     share.registration!=='present'||share.identity_matches!==true||
     !Number.isInteger(share.desired_revision))throw Error('Required share registration is not verified on '+n.node);
  if(share.mount_state==='matching')return false;
  if(share.mount_state!=='absent')throw Error('Required share mount state is not verified; refresh and inspect');
  if(share.mount_policy==='manual')throw Error('Required share uses Manual policy; mount it first in Shares');
  if(!['on-demand','always'].includes(share.mount_policy))throw Error('Required share mount policy is not verified');
  set('write-result','Mounting '+(share.name??share.id)+' on '+n.node+' before attachment…');
  // The share revision binds the existing guarded mount request to its current
  // policy and assignment. Wait for success before changing attachment intent.
  await executeAction({node:n.node,share_id:share.id,expected_revision:share.desired_revision},'prepare-action','share-mount');
  return true;
}
// Shell snippets are displayed as text only and never run by the application.
function shellQuote(value){return "'"+String(value).replaceAll("'","'\\''")+"'";}
function guestSetupCommands(a,share){
  const tag=a.dirid;
  if(a.type!=='vm'||a.mapping_matches!==true||!a.configured||!(/^[a-f0-9]{32}$/.test(a.id??''))||
     !/^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/.test(tag??''))return null;
  const path=a.guest_path||'/mnt/share-'+a.id;
  if(!path.startsWith('/')||path==='/'||/[\x00-\x1f\x7f]/.test(path)||
     path.split('/').some(p=>p==='..'||p==='.')||path.startsWith('/proc/')||
     path.startsWith('/sys/')||path.startsWith('/dev/'))return null;
  const qpath=shellQuote(path),qtag=shellQuote(tag);
  const shortcut=shellQuote((share?.name??'share').replace(/[^A-Za-z0-9._-]/g,'_').slice(0,80)+'-'+a.id.slice(0,8));
  // mountpoint prevents stacking a new filesystem on an existing mount.
  const manual='sudo mkdir -p -- '+qpath+' && if ! mountpoint -q -- '+qpath+
    '; then if contents=$(sudo find '+qpath+' -mindepth 1 -maxdepth 1 -print -quit) && [ -z "$contents" ]; then sudo mount -t virtiofs -- '+qtag+' '+qpath+'; else echo "Mount directory is not empty; refusing to cover files."; fi; else findmnt --mountpoint '+qpath+'; fi';
  const fstab=/[#"']/.test(path)?'Mount path contains characters requiring manual fstab review.':tag+' '+path.replaceAll('\\','\\134').replaceAll(' ','\\040').replaceAll('\t','\\011')+
    ' virtiofs nofail,x-systemd.automount,x-systemd.mount-timeout=10s 0 0';
  const desktop='desktop="$(xdg-user-dir DESKTOP)" && test -n "$desktop" && test -d "$desktop" && ln -sT -- '+qpath+' "$desktop"/'+shortcut;
  return {manual,fstab,desktop};
}
function showGuestSetup(a,share){
  const commands=guestSetupCommands(a,share);
  if(!commands)return;
  set('guest-setup-target',guestLabel(a.vmid)+' · '+(share?.name??a.share_id)+(a.pending?' · after next power cycle':''));
  for(const key of ['manual','fstab','desktop'])el('guest-setup-'+key).value=commands[key];
  el('guest-setup-dialog').showModal();
}
el('guest-setup-close').addEventListener('click',()=>el('guest-setup-dialog').close());
for(const key of ['manual','fstab','desktop']){
  el('guest-setup-copy-'+key).addEventListener('click',async()=>{
    const field=el('guest-setup-'+key);
    try{await navigator.clipboard.writeText(field.value);set('guest-setup-note','Copied.');}
    catch{field.select();set('guest-setup-note','Select and copy the command manually.');}
  });
}
async function agentAdmin(message){
  const inspect=message.action==='inspect';
  const options={method:'POST',headers:{'X-PVEShare-UI':'1','Content-Type':'application/json'},body:JSON.stringify(message),cache:'no-store'};
  for(let attempt=0;;attempt++){
    let r;
    try{r=await managementFetch('/api/v1/agent/admin',options);}
    catch(e){
      if(inspect&&attempt===0&&e instanceof TypeError){await sleep(1000);continue;}
      if(e instanceof TypeError)throw Error(inspect?'Guest agent inspection unavailable; refresh to retry.':'Guest agent request outcome uncertain; refresh and verify before retrying.');
      throw e;
    }
    // Inspection is read-only; enrollment, rotation, revocation and policy
    // writes must never be automatically replayed after an uncertain response.
    if(inspect&&attempt===0&&[429,502,503,504].includes(r.status)){
      await r.text().catch(()=>{});await sleep(1000);continue;
    }
    return managementResult(r,inspect?'Guest agent inspection unavailable':'Guest agent request unavailable or uncertain');
  }
}
function guestAgentInstallCommand(endpoint,vmid,digest){
  if(!/^[a-f0-9]{64}$/.test(digest??''))throw Error('Agent installer unavailable; update the WebApp.');
  const script=[
    'set -euo pipefail',
    'umask 077',
    'read -rsp "Paste the guest enrollment token (shown once): " token; echo',
    '[[ $token =~ ^[a-f0-9]{64}$ ]] || { echo "Invalid token" >&2; exit 1; }',
    'tmp=$(mktemp -d)',
    "trap 'rm -rf -- \"$tmp\"' EXIT",
    'cd "$tmp"',
    'printf "Authorization: Bearer %s\\n" "$token" | curl -q --header @- --fail --silent --show-error --proto =https --connect-timeout 10 --max-time 60 --max-filesize 262144 --output agent.tar.gz '+shellQuote(endpoint+'/api/v1/agent/install.tar.gz'),
    'printf "%s  agent.tar.gz\\n" '+shellQuote(digest)+' | sha256sum -c -',
    'tar -xzf agent.tar.gz --no-same-owner',
    'printf "%s\\n" "$token" | bash ./install.sh "$@"',
    'unset token'
  ].join('\n');
  return 'sudo bash -c '+shellQuote(script)+' -- '+shellQuote(endpoint)+' '+shellQuote(vmid);
}
function disableAgentActions(){
  for(const id of ['agent-enroll','agent-rotate','agent-revoke','agent-save','agent-policy','agent-read-only','agent-shortcut'])el(id).disabled=true;
}
async function refreshAgentDialog(){
  if(!agentTarget)return;
  const target=agentTarget;
  disableAgentActions();
  el('agent-refresh').disabled=true;
  set('agent-state','Verifying guest enrollment and attachment…');
  set('agent-runtime','');
  try{
    const d=await agentAdmin({action:'inspect',node:target.node,vmid:target.vmid});
    if(agentTarget!==target)return;
    const attachment=Array.isArray(d.attachments)&&d.attachments.some(a=>a.id===target.id);
    const settings=d.settings?.[target.id]??{policy:'manual',read_only:false,shortcut:false};
    const install=guestAgentInstallCommand(d.endpoint,target.vmid,d.bundle_sha256);
    el('agent-policy').value=settings.policy;
    el('agent-read-only').checked=settings.read_only;
    el('agent-shortcut').checked=settings.shortcut;
    el('agent-enroll').disabled=d.enrolled!==false;
    el('agent-rotate').disabled=d.enrolled!==true;
    el('agent-revoke').disabled=d.enrolled!==true;
    const editable=d.enrolled===true&&d.requires_rotation===false&&attachment;
    for(const id of ['agent-save','agent-policy','agent-read-only','agent-shortcut'])el(id).disabled=!editable;
    const seen=d.status?.last_seen;
    set('agent-state',d.requires_rotation===true?'Re-enrollment required: rotate guest token before saving policy':!d.enrolled?'Not enrolled; enroll VM before saving policy':!attachment?'Attachment identity not verified; policy read-only':seen?'Last contact: '+time(seen)+(Date.now()-seen>180000?' (stale)':''):'Enrolled; waiting for first contact');
    const reported=d.status?.attachments?.find(a=>a.id===target.id);
    const reportedAt=d.status?.report_at;
    const stale=!reportedAt||Date.now()-reportedAt>180000;
    set('agent-runtime',reported?(stale?'Current mount unknown; last guest report: ':'Guest self-report: ')+reported.state:'No guest runtime report for this attachment');
    el('agent-install-command').value=install;
  }catch(e){
    if(agentTarget===target){disableAgentActions();set('agent-state','Guest enrollment unverified; refresh to retry.');el('agent-install-command').value='';}
    throw e;
  }finally{if(agentTarget===target)el('agent-refresh').disabled=false;}
}
async function inspectAgentDialog(){
  if(agentBusy||!agentTarget)return;
  const target=agentTarget;
  agentBusy=true;
  set('agent-note','');
  try{await refreshAgentDialog();}catch(e){if(agentTarget===target)set('agent-note',e.message);}
  finally{agentBusy=false;}
}
async function openAgentDialog(n,a){
  if(agentBusy)return;
  agentTarget={node:n.node,vmid:String(a.vmid),id:a.id};
  set('agent-target',guestLabel(a.vmid)+' · '+(n.shares?.find(s=>s.id===a.share_id)?.name??a.share_id));
  set('agent-note','');el('agent-install-command').value='';el('agent-token').value='';el('agent-token-row').hidden=true;
  disableAgentActions();
  el('agent-settings-dialog').showModal();
  await inspectAgentDialog();
}
async function agentChange(action){
  if(agentBusy||!agentTarget)return;
  const target=agentTarget;
  if(action==='rotate'||action==='revoke'){
    if(!window.confirm(action==='rotate'?'Rotate this VM token? The old agent must be re-enrolled.':'Revoke this VM token? Existing guest mounts are preserved.'))return;
  }
  const message={action,node:target.node,vmid:target.vmid};
  if(action==='set-policy'){
    if(el('agent-save').disabled)return;
    message.attachment_id=target.id;
    message.settings={policy:el('agent-policy').value,read_only:el('agent-read-only').checked,shortcut:el('agent-shortcut').checked};
  }
  agentBusy=true;disableAgentActions();el('agent-refresh').disabled=true;
  try{
    const d=await agentAdmin(message);
    if(agentTarget!==target)return;
    if(d.token){el('agent-token').value=d.token;el('agent-token-row').hidden=false;}
    else if(action==='revoke'){el('agent-token').value='';el('agent-token-row').hidden=true;}
    const note=action==='set-policy'?'Policy saved. Agent applies it on its next successful sync.':action==='revoke'?'Token revoked. Existing mounts are unchanged.':'Copy the token now; it will not be shown again.';
    set('agent-note',note);
    try{await refreshAgentDialog();}catch(e){if(agentTarget===target)set('agent-note',note+' Refresh failed: '+e.message);}
  }catch(e){if(agentTarget===target){set('agent-state','Guest enrollment unverified; refresh before retrying.');set('agent-note',e.message);}}
  finally{agentBusy=false;if(agentTarget===target)el('agent-refresh').disabled=false;}
}
for(const [id,action] of [['agent-enroll','enroll'],['agent-rotate','rotate'],['agent-revoke','revoke'],['agent-save','set-policy']])
  el(id).addEventListener('click',()=>agentChange(action));
el('agent-refresh').addEventListener('click',inspectAgentDialog);
el('agent-close').addEventListener('click',()=>el('agent-settings-dialog').close());
el('agent-settings-dialog').addEventListener('close',()=>{agentTarget=null;el('agent-token').value='';el('agent-token-row').hidden=true;});
for(const [button,field] of [['agent-copy-token','agent-token'],['agent-copy-install','agent-install-command']])
  el(button).addEventListener('click',async()=>{try{await navigator.clipboard.writeText(el(field).value);set('agent-note','Copied.');}catch{el(field).select();set('agent-note','Select and copy manually.');}});
function attachmentActions(n,a,mode){
  const wrap=document.createElement('div');wrap.className='share-actions';
  if(!(mode==='standalone'||(mode==='clustered'&&clusterCatalog))||!n.current||a.owner_node!==n.node||!Number.isInteger(a.desired_revision)){
    wrap.textContent=a.findings?.includes('guest-instance-unbound-or-mismatch')?'Guest identity unverified — adopt or review on Proxmox':'Unavailable';return wrap;
  }
  const effects=mode==='standalone'||clusterEffects;
  const base={node:n.node,attachment_id:a.id,expected_revision:a.desired_revision};
  const verified=a.registration==='present';
  const permitted=a.allowed_nodes===null||a.allowed_nodes===undefined||a.allowed_nodes.includes(n.node);
  const edit=document.createElement('button');edit.className='secondary';edit.textContent='Edit nodes';edit.disabled=writeBusy;
  edit.addEventListener('click',()=>showAttachmentEdit(n,a).catch(e=>set('write-result',e.message)));wrap.append(edit);
  small(wrap,'Allowed: '+(a.allowed_nodes?.join(', ')??'legacy placement'));
  if(!permitted)small(wrap,'Owner outside allowed nodes');
  if(!verified){
    small(wrap,a.registration==='not-observed'?'Automatic registration pending':'Registration unverified');
    if(effects&&permitted&&a.registration==='not-observed'){
      const b=document.createElement('button');b.className='secondary';b.textContent='Inspect registration';b.disabled=writeBusy;
      b.addEventListener('click',()=>writeFlow(()=>inspectRegistration(base,'prepare-attachment-action','attachment-register')));wrap.append(b);
    }
  }
  const share=n.shares?.find(s=>s.id===a.share_id);
  if(guestAgentEnabled&&(mode==='standalone'||mode==='clustered'&&clusterCatalog)&&a.type==='vm'){
    const b=document.createElement('button');b.className='secondary';b.textContent='Guest agent';
    b.disabled=writeBusy;b.addEventListener('click',()=>openAgentDialog(n,a));wrap.append(b);
  }
  if(verified&&guestSetupCommands(a,share)){
    const b=document.createElement('button');b.className='secondary';b.textContent='Guest setup';
    b.addEventListener('click',()=>showGuestSetup(a,share));wrap.append(b);
  }
  const policy=async(desired_attached,startup_enabled)=>{
    const r=await operation({...base,command:'set-attachment-policy',desired_attached,startup_enabled});
    return {...base,expected_revision:r.attachment.revision};
  };
  liveSwitch(wrap,'Attach',verified&&typeof a.configured==='boolean'?a.configured:null,effects&&verified&&(permitted||a.configured===true),async enabled=>{
    let action=enabled?'attachment-attach':a.pending===true?'attachment-cancel-pending':'attachment-detach';
    if(enabled&&mode==='standalone'){
      const {power_state}=await operation({...base,command:'attachment-power-state'});
      if(power_state==='running'){
        if(window.confirm('Guest '+a.vmid+' is running. Approve graceful shutdown, attach, and start? Cancel to consider attaching later.')){
          action='attachment-restart-attach';
        }else{
          if(!window.confirm(a.type==='vm'?'Prepare attachment for the next full stop/start without shutting down the VM now?':'Save desired attachment without shutting down the container? Native deferred LXC staging is not yet validated; attach manually when stopped.'))return;
          if(a.type==='vm')action='attachment-stage';
          else {await policy(true,false);set('write-result','Desired attachment saved; attach when the container is stopped.');return;}
        }
      }else if(power_state==='stopped'){
        if(!window.confirm('Attach share to stopped guest '+a.vmid+'? It will remain stopped.'))return;
      }else throw Error('Guest power state is unverified or locked; no changes made');
    }else if(!window.confirm((enabled?'Attach':a.pending?'Cancel pending attachment for':'Detach')+' share for '+a.type+' '+a.vmid+'?'+
       (a.pending&&!enabled?' No shutdown will be requested.':' Guest must be stopped.')))return;
    const mountedFirst=enabled?await ensureAttachmentMount(n,a):false;
    try{
      const next=await policy(enabled,enabled&&a.startup_enabled===true);
      if(!enabled&&a.service_enabled===true)await executeAction(next,'prepare-attachment-action','attachment-disable-startup');
      await executeAction(next,'prepare-attachment-action',action);
    }catch(e){
      if(mountedFirst)throw Error('Required share mounted; attachment not confirmed: '+e.message);
      throw e;
    }
  });
  liveSwitch(wrap,'Startup',verified&&typeof a.service_enabled==='boolean'?a.service_enabled:null,
    effects&&verified&&(a.service_enabled===true||permitted&&a.configured===true&&a.pending!==true),async enabled=>{
      if(!window.confirm((enabled?'Enable':'Disable')+' attachment startup?'))return;
      const next=await policy(enabled||a.desired_attached===true,enabled);
      await executeAction(next,'prepare-attachment-action',enabled?'attachment-enable-startup':'attachment-disable-startup');
  });
  if(effects&&(verified||a.registration==='not-observed')){
    const b=document.createElement('button');b.className='secondary';b.textContent='Remove attachment';b.disabled=writeBusy;
    b.addEventListener('click',()=>writeFlow(async()=>{
      if(!window.confirm('Remove this attachment? Startup will be disabled and the device detached if configured. '+(a.configured===true?'The guest must be stopped for detachment. ':'An already detached definition can be removed without stopping the guest. ')+'No guest or NAS files will be deleted.'))return;
      if(verified&&typeof a.configured!=='boolean')throw Error('Attachment device state is unverified');
      const next=a.desired_attached||a.startup_enabled?await policy(false,false):base;
      if(verified){
        await executeAction(next,'prepare-attachment-action','attachment-disable-startup');
        if(a.configured===true)await executeAction(next,'prepare-attachment-action',a.pending===true?'attachment-cancel-pending':'attachment-detach');
      }
      await executeAction(next,'prepare-attachment-action','attachment-remove');
      set('write-result','Attachment removed');
    }));wrap.append(b);
  }
  return wrap;
}
el('create-attachment').addEventListener('submit',async e=>{e.preventDefault();
  if(writeBusy||guestLoading||el('attach-submit').disabled)return;
  let credentials=null;
  await writeFlow(async()=>{
    const vmid=el('attach-vmid').value,share_id=el('attach-share').value;
    const selected=new Set(attachSelected??[]),data=last;
    const route=routeNode(data,selected);
    if(!route||!validSelection(data,selected))throw Error('Select a current guest node');
    const {guest}=await operation({command:'resolve-guest',node:route.node,vmid});
    if(!guest.guest_instance)throw Error('Guest enrollment required: add a Share Manager instance tag in Proxmox.');
    const guestPath=el('attach-path').value;
    if(!((guest.type==='vm'&&guestPath==='')||(guestPath.startsWith('/mnt/')&&!guestPath.endsWith('/')&&
      !guestPath.split('/').slice(1).some(p=>!p||p==='.'||p==='..')&&!/[\x00-\x1f\x7f,\\]/.test(guestPath))))
      throw Error('Guest mount path must be below /mnt, for example /mnt/nas/work.');
    const owner=memberNodes(data).find(n=>n.node===guest.node&&n.current&&selected.has(n.node));
    if(!owner)throw Error('Guest '+vmid+' is owned by '+guest.node+'; select its current node and refresh');
    if(!window.confirm('Create attachment for guest '+vmid+' on '+guest.node+'? Missing share assignments will be added automatically. The guest device is not attached until requested.'))return;
    const attachment_id=[...crypto.getRandomValues(new Uint8Array(16))].map(v=>v.toString(16).padStart(2,'0')).join('');
    const {share,added}=await ensureAttachmentShare(guest.node,share_id,selected);
    let r;
    try{
      r=await operation({command:'create-attachment',node:guest.node,share_id,attachment_id,
        vmid,guest_instance:guest.guest_instance,nodes:[...selected],subdir:el('attach-subdir').value,guest_path:guestPath});
    }catch(e){throw Error((added.length?'Share assignments added ('+added.join(', ')+'); attachment creation not confirmed: ':'Attachment creation not confirmed: ')+e.message);}
    el('attach-vmid').value='';attachSelected=null;refreshAttachmentOptions(last);el('attach-subdir').value='';el('attach-path').value='';
    credentials=await attachmentCredentials(data,share,selected);
    reportAttachmentCredentials(credentials,'Attachment definition created: '+r.attachment.id+' · guest '+vmid+' on '+guest.node+'.');
  });
  promptAttachmentCredentials(credentials);
});
el('create-share').addEventListener('submit',async e=>{
  e.preventDefault();
  if(writeBusy||!createSelected||!validSelection(last,createSelected))return;
  const selected=[...createSelected],route=routeNode(last,createSelected),available=provisionableNodes(last,selected);
  const name=el('create-name').value,server=el('create-server').value,policy=el('create-policy').value;
  const file_mode=el('create-file-mode').value||'0666',dir_mode=el('create-dir-mode').value||'0777';
  if(!validMode(file_mode)||!validMode(dir_mode)){set('write-result','Invalid octal permission mode.');return;}
  if(!window.confirm('Create share on '+selected.join(', ')+'? Registration follows after credentials are provisioned. No mount will occur.'))return;
  let created=null;
  await writeFlow(async()=>{
    const bytes=crypto.getRandomValues(new Uint8Array(16));
    const share_id=[...bytes].map(v=>v.toString(16).padStart(2,'0')).join('');
    const r=await operation({command:'create-share',node:route.node,nodes:selected,share_id,name,server,policy,file_mode,dir_mode});
    created={id:r.share.id,name:r.share.name,desired_revision:r.share.revision};
    set('write-result','Definition created on '+selected.join(', ')+'. Offline nodes will need credentials when reachable.');
    el('create-name').value='';el('create-server').value='';
  });
  if(created&&available.length)showCredentialDialog({node:available[0]},created,false,available);
});
function nodeEnrollmentActions(n,data){
  const wrap=document.createElement('div');wrap.className='share-actions';
  const state=n.enrollment?.state??'unknown';
  if(n.enrollment?.rotation_pending)wrap.append(pill('Rotation staged','warn'));
  wrap.append(pill(state==='paired'?'Paired':state==='enrolled'?'Enrolled':state==='pending'?'Invitation pending':state==='revoked'?'Revoked':'Not enrolled',['paired','enrolled'].includes(state)?'good':'warn'));
  const b=document.createElement('button');b.type='button';b.className='secondary';
  b.textContent=['paired','enrolled'].includes(state)?'Manage enrollment':'Enroll';
  b.disabled=state==='unknown'||(!['paired','enrolled','pending'].includes(state)&&!(data.roster_verified&&data.mode==='clustered'&&n.member_online===true));
  b.addEventListener('click',()=>openNodeEnrollment(n,data));wrap.append(b);return wrap;
}
function openNodeEnrollment(n,data){
  if(nodeEnrollmentBusy)return;
  nodeEnrollmentTarget={node:n.node};
  set('node-enrollment-target',n.node);
  const state=n.enrollment?.state;
  set('node-enrollment-status',state==='paired'?'Manually paired. Rotation requires administrator approval and the existing node key.':state==='enrolled'?'Enrolled with its own certificate and node credential.':state==='pending'?'An invitation is pending. A new invitation cancels the old one.':state==='revoked'?'WebApp trust revoked. Re-enrollment requires a fresh certificate key and token.':'Not enrolled.');
  const known=['paired','enrolled'].includes(state)&&n.enrollment?.endpoint;
  if(n.enrollment?.rotation_pending)set('node-enrollment-status','Rotation staged. Resume the node rotation helper; do not manually revert identity.');
  el('node-enrollment-rotate').hidden=!known||n.enrollment?.rotation_pending===true;
  el('node-enrollment-cancel-rotation').hidden=n.enrollment?.rotation_invited!==true;
  el('node-enrollment-rotate').disabled=el('node-enrollment-cancel-rotation').disabled=location.protocol!=='https:';
  el('node-address-row').hidden=!known||n.enrollment?.rotation_pending===true;
  set('node-current-address',known?'Current API address: '+n.enrollment.host:'');
  el('node-address-command').value=known?'bash deploy/announce-paired-node-address.sh '+shellQuote(n.enrollment.endpoint)+' NEW_LOCAL_IP':'';
  el('node-enrollment-ip-row').hidden=['paired','enrolled'].includes(state);
  el('node-enrollment-ip').value='';
  el('node-enrollment-invite').hidden=['paired','enrolled'].includes(state);
  el('node-enrollment-invite').disabled=location.protocol!=='https:'||!data.roster_verified||data.mode!=='clustered'||n.member_online!==true;
  el('node-enrollment-cancel').hidden=state!=='pending';
  el('node-enrollment-revoke').hidden=n.enrollment?.managed!==true;
  el('node-retirement-row').hidden=!known;
  el('node-retirement-command').value=known?'bash deploy/retire-paired-node.sh '+shellQuote(n.node):'';
  set('node-retirement-note',n.enrollment?.managed?'Run the local retirement command after revoking WebApp trust.':'Root-paired node: local API shutdown only; changing fixed WebApp trust requires coordinated offline recovery.');
  el('node-enrollment-cancel').disabled=el('node-enrollment-revoke').disabled=location.protocol!=='https:';
  el('node-enrollment-secret').hidden=true;el('node-enrollment-token').value='';el('node-enrollment-command').value='';
  set('node-enrollment-note',location.protocol!=='https:'?'Open the HTTPS WebApp URL to manage invitations.':'');
  el('node-enrollment-dialog').showModal();
}
async function nodeEnrollmentChange(action){
  if(!nodeEnrollmentTarget||nodeEnrollmentBusy)return;
  const target=nodeEnrollmentTarget;
  if(action==='rotate'&&!window.confirm('Rotate certificate and token for '+target.node+'? Pause management activity; run the helper on that node.'))return;
  if(action==='revoke'&&!window.confirm('Revoke WebApp trust for '+target.node+' (including any staged replacement)? This does not stop the node API. Run the local retirement helper to disable it. Existing mounts and queued operations remain unchanged.'))return;
  const message={action,node:target.node};
  if(action==='invite'){
    message.host=el('node-enrollment-ip').value.trim();
    if(!/^(?:\d{1,3}\.){3}\d{1,3}$/.test(message.host)){set('node-enrollment-note','Enter the node management IPv4 address.');return;}
  }
  nodeEnrollmentBusy=true;
  for(const id of ['node-enrollment-invite','node-enrollment-cancel','node-enrollment-revoke','node-enrollment-rotate','node-enrollment-cancel-rotation'])el(id).disabled=true;
  try{
    const response=await managementFetch('/api/v1/nodes/enrollment/admin',{method:'POST',headers:{'X-PVEShare-UI':'1','Content-Type':'application/json'},body:JSON.stringify(message),cache:'no-store'});
    const d=await response.json();if(!response.ok||d.ok!==true)throw Error(d.error??'Enrollment unavailable');
    if(nodeEnrollmentTarget!==target)return;
    if(action==='invite'||action==='rotate'){
      el('node-enrollment-token').value=d.token;
      el('node-enrollment-command').value=(action==='rotate'?'bash deploy/rotate-paired-node.sh ':'bash deploy/enroll-paired-node.sh ')+shellQuote(d.endpoint);
      el('node-enrollment-secret').hidden=false;
      el(action==='rotate'?'node-enrollment-cancel-rotation':'node-enrollment-cancel').hidden=false;
      set('node-enrollment-status','Invitation pending until '+time(d.expires_at)+'.');
      set('node-enrollment-note',action==='rotate'?'Run on the already paired node. Paste the invitation at the hidden prompt. If interrupted, resume using the helper with --resume.':'Prepare and activate paired HTTPS on the new node first, then run the command from its repository. Paste the invitation only at the hidden prompt.');
    }else{
      el('node-enrollment-token').value='';el('node-enrollment-command').value='';el('node-enrollment-secret').hidden=true;
      el('node-enrollment-dialog').close();
    }
    refresh(false);
  }catch(e){if(nodeEnrollmentTarget===target)set('node-enrollment-note',e.message);}
  finally{
    nodeEnrollmentBusy=false;
    if(nodeEnrollmentTarget===target){
      const n=last?.nodes?.find(x=>x.node===target.node),state=n?.enrollment?.state;
      el('node-enrollment-invite').disabled=location.protocol!=='https:'||!last?.roster_verified||last.mode!=='clustered'||n?.member_online!==true||['paired','enrolled'].includes(state);
      el('node-enrollment-cancel').disabled=el('node-enrollment-revoke').disabled=el('node-enrollment-rotate').disabled=el('node-enrollment-cancel-rotation').disabled=location.protocol!=='https:';
    }
  }
}
for(const action of ['invite','cancel','revoke','rotate','cancel-rotation'])el('node-enrollment-'+action).addEventListener('click',()=>nodeEnrollmentChange(action));
el('node-enrollment-close').addEventListener('click',()=>el('node-enrollment-dialog').close());
el('node-enrollment-dialog').addEventListener('close',()=>{
  nodeEnrollmentTarget=null;el('node-retirement-command').value='';el('node-retirement-row').hidden=true;el('node-address-command').value='';el('node-address-row').hidden=true;el('node-enrollment-token').value='';el('node-enrollment-command').value='';el('node-enrollment-secret').hidden=true;
});
el('node-retirement-copy').addEventListener('click',async()=>{const field=el('node-retirement-command');try{await navigator.clipboard.writeText(field.value);set('node-enrollment-note','Copied local retirement command.');}catch{field.select();}});
el('node-address-copy').addEventListener('click',async()=>{const field=el('node-address-command');try{await navigator.clipboard.writeText(field.value);set('node-enrollment-note','Copied. Replace NEW_LOCAL_IP with the node address.');}catch{field.select();}});
for(const id of ['token','command'])el('node-enrollment-copy-'+id).addEventListener('click',async()=>{
  const field=el('node-enrollment-'+id);
  try{await navigator.clipboard.writeText(field.value);set('node-enrollment-note','Copied.');}
  catch{field.select();set('node-enrollment-note','Select and copy manually.');}
});

async function authPost(action,message){
  const response=await fetch('/api/v1/auth/'+action,{method:'POST',headers:{'X-PVEShare-UI':'1','Content-Type':'application/json'},body:JSON.stringify(message),cache:'no-store'});
  const d=await response.json();
  if(!response.ok||d.ok!==true)throw Error(d.error??'Authentication unavailable');
  return d;
}
function showLogin(note='',unavailable=false){
  el('admin-http-warning').hidden=location.protocol==='https:';
  set('admin-login-note',note);
  el('admin-login-submit').disabled=unavailable;el('admin-retry').hidden=!unavailable;
  if(!el('admin-login-dialog').open)el('admin-login-dialog').showModal();
}
el('admin-login-dialog').addEventListener('cancel',e=>e.preventDefault());
el('admin-retry').addEventListener('click',()=>location.reload());
el('admin-login-form').addEventListener('submit',async e=>{
  e.preventDefault();const button=el('admin-login-submit');if(button.disabled)return;button.disabled=true;
  const password=el('admin-login-password').value;el('admin-login-password').value='';
  try{await authPost('login',{password});location.reload();}
  catch(e){set('admin-login-note',e.message);button.disabled=false;}
});
el('admin-change-open').addEventListener('click',()=>{
  el('admin-change-form').reset();set('admin-change-note','');el('admin-change-dialog').showModal();
});
el('admin-change-close').addEventListener('click',()=>el('admin-change-dialog').close());
el('admin-change-dialog').addEventListener('close',()=>{el('admin-change-form').reset();set('admin-change-note','');});
el('admin-change-form').addEventListener('submit',async e=>{
  e.preventDefault();const button=el('admin-change-submit');if(button.disabled)return;
  const current_password=el('admin-current-password').value,new_password=el('admin-new-password').value;
  if(new_password!==el('admin-confirm-password').value){set('admin-change-note','New passwords do not match.');return;}
  button.disabled=true;el('admin-change-form').reset();
  try{await authPost('change',{current_password,new_password});location.reload();}
  catch(e){set('admin-change-note',e.message);button.disabled=false;}
});
el('admin-logout').addEventListener('click',async()=>{
  const button=el('admin-logout');button.disabled=true;
  try{await authPost('logout',{});location.reload();}
  catch(e){set('notice',e.message);button.disabled=false;}
});
async function initialize(){
  try{
    const r=await fetch('/api/v1/auth/status',{cache:'no-store'}),a=await r.json();
    if(!r.ok||typeof a.enabled!=='boolean'||typeof a.authenticated!=='boolean')throw Error('Authentication unavailable.');
    if(a.enabled&&!a.authenticated){showLogin();return;}
    el('admin-change-open').hidden=!a.enabled;el('admin-logout').hidden=!a.enabled;
    el('dashboard-sidebar').hidden=false;el('overview').hidden=false;
  }catch{showLogin('Authentication status unavailable. Retry after checking the WebApp service.',true);return;}
  try{const r=await fetch('/api/v1/health',{cache:'no-store'});const h=await r.json();
    nodeEnrollmentEnabled=h.node_enrollment_enabled===true;el('node-enrollment-heading').hidden=!nodeEnrollmentEnabled;
    guestAgentEnabled=h.guest_agent_enabled===true;writeEnabled=h.write_enabled===true;clusterCatalog=h.cluster_catalog_enabled===true;clusterEffects=clusterCatalog&&h.cluster_effects_enabled===true;
    el('write-panel').hidden=!writeEnabled;el('action-heading').hidden=!writeEnabled;el('attachment-action-heading').hidden=!writeEnabled;
    set('sidebar-mode',writeEnabled?'Share management':'Read-only dashboard');set('footer-mode',writeEnabled?'Live observations · Queued operations':'Live discovery only');
  }catch{}
  refresh(false);
}
initialize();
