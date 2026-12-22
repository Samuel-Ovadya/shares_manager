'use strict';
const el=id=>document.getElementById(id);
const label=x=>x==null?'Unknown':String(x);
let pending=false, timer=null, configured=false, last=null, writeEnabled=false, clusterCatalog=false, clusterEffects=false, writeBusy=false, credentialTarget=null, refreshAgain=false, shareEditTarget=null;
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
  last=null;if(writeEnabled){el('create-share').querySelector('button').disabled=true;el('create-attachment').querySelector('button').disabled=true;}['node-count','share-count','mount-count','attachment-count'].forEach(x=>set(x,'—'));
  set('node-detail','Membership unverified');set('timestamp','No current observations');set('mode','No verified live inventory');
  rows('node-rows',[],5,message);rows('share-rows',[],writeEnabled?7:6,message);rows('attachment-rows',[],writeEnabled?9:8,message);
}
function render(data){
  last=data;
  const nodes=data.nodes??[],current=nodes.filter(n=>n.current),known=data.roster_verified;
  const complete=known&&data.current_node_count===data.expected_node_count&&current.every(n=>n.complete_for_absence===true);
  const shares=current.flatMap(n=>(n.shares??[]).filter(s=>s.registration==='present'));
  const attachments=current.flatMap(n=>(n.attachments??[]).filter(a=>a.ownership==='local'));
  if(writeEnabled){const sel=el('create-node'),old=sel.value;sel.replaceChildren();for(const n of current.filter(n=>data.mode==='standalone'||(data.mode==='clustered'&&clusterCatalog))){const o=document.createElement('option');o.value=n.node;o.textContent=n.node;sel.append(o);}if([...sel.options].some(o=>o.value===old))sel.value=old;el('create-share').querySelector('button').disabled=!sel.options.length||writeBusy;}
  if(writeEnabled)refreshAttachmentOptions(data);
  set('mode',data.mode?data.mode+' · '+(data.kind==='extended'?'connectivity observation':'base observation'):'Membership unknown');
  set('node-count',known?data.current_node_count+' / '+data.expected_node_count:'—');
  set('node-detail',known?'Verified roster':'Membership unverified');
  set('share-count',current.length?(complete?'':'≥ ')+shares.length:'—');
  set('mount-count',current.length?(complete?'':'≥ ')+shares.filter(s=>s.mount_state==='matching').length:'—');
  set('attachment-count',current.length?(complete?'':'≥ ')+attachments.length:'—');
  set('timestamp','Snapshot '+time(data.generated_at));
  rows('node-rows',nodes.map(n=>[n.node,boolean(n.member_online,'Online','Offline'),n.current?pill('Current','good'):pill(n.error??'Unverified','warn'),time(n.observed_at),n.warning_count]),5,'No node evidence.');
  for(const filter of ['share-node-filter','attachment-node-filter']){
    if(el(filter))options(el(filter),[['','All nodes'],...nodes.map(n=>[n.node,n.node])]);
  }
  const shareNodes=nodes.filter(n=>!el('share-node-filter').value||n.node===el('share-node-filter').value);
  const attachmentNodes=nodes.filter(n=>!el('attachment-node-filter').value||n.node===el('attachment-node-filter').value);
  rows('share-rows',shareNodes.flatMap(n=>(n.shares??[]).map(s=>[s.name??s.id,n.node,s.mount_point,state(s.mount_state,n.current),n.current?boolean(s.service_enabled,'Enabled','Disabled'):pill('Unverified','warn'),n.current?boolean(s.nas_reachable,'Reachable','Unreachable'):pill('Unverified','warn'),...(writeEnabled?[shareActions(n,s,data.mode)]:[])])),writeEnabled?7:6,'No reported shares; absence is not established for unavailable nodes.');
  rows('attachment-rows',attachmentNodes.flatMap(n=>(n.attachments??[]).filter(a=>a.ownership!=='remote').map(a=>[(a.type??'Guest')+' '+label(a.vmid),a.owner_node??n.node,a.share_id,a.guest_path,n.current?boolean(a.configured,'Yes','No'):pill('Unverified','warn'),state(a.runtime,n.current),n.current?boolean(a.desired_attached,'Attached','Detached'):pill('Unverified','warn'),n.current?label(a.service_enabled===null?'Unknown':a.service_enabled?'Enabled':'Disabled')+' / desired '+label(a.startup_enabled===null?'Unknown':a.startup_enabled?'Enabled':'Disabled'):'Unverified',...(writeEnabled?[attachmentActions(n,a,data.mode)]:[])])),writeEnabled?9:8,'No reported owner-local attachments.');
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
    const res=await fetch('/api/v1/dashboard'+(extended?'?extended=true':''),{headers:{'X-PVEShare-UI':'1'},cache:'no-store'});
    const data=await res.json();
    if(!res.ok){if(data.error==='node-source-not-configured')configured=false;throw Error(data.error??'unavailable');}
    configured=true;render(data);
  }catch(e){
    clear('No current evidence.');
    set('notice',e.message==='node-source-not-configured'?'WebApp ready. No node source configured yet.':'Observation unavailable. Refresh to retry.');
    el('notice').className='notice warn';
  }finally{pending=false;el('refresh').disabled=false;el('extended').disabled=!configured;if(refreshAgain){refreshAgain=false;refresh(false);}else schedule();}
}
el('refresh').addEventListener('click',()=>refresh(false));
el('extended').addEventListener('click',()=>refresh(true));
for(const id of ['share-node-filter','attachment-node-filter'])el(id).addEventListener('change',()=>{if(last)render(last);});
document.addEventListener('visibilitychange',()=>{if(document.hidden){clearTimeout(timer);timer=null;}else if(configured)refresh(false);});
async function operation(message){
  const response=await fetch('/api/v1/ops',{method:'POST',headers:{'X-PVEShare-UI':'1','Content-Type':'application/json'},body:JSON.stringify(message),cache:'no-store'});
  const result=await response.json();
  if(!response.ok||result.ok!==true)throw Error(result.error??'Operation unavailable or uncertain');
  return result;
}
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
async function awaitOperation(node,id){
  for(let i=0;i<45&&!document.hidden;i++){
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
  finally{writeBusy=false;if(!document.hidden)refresh(false);}
}
function showCredentialDialog(n,s,update=false){
  if(writeBusy||el('credential-dialog').open)return;
  credentialTarget={node:n.node,share_id:s.id,expected_revision:s.desired_revision};
  el('credential-form').reset();
  set('credential-target',(s.name??s.id)+' · '+n.node);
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
  credentialTarget=null;
});
el('credential-form').addEventListener('submit',e=>{
  e.preventDefault();
  if(!credentialTarget||writeBusy)return;
  const target=credentialTarget;
  const username=el('credential-username').value,password=el('credential-password').value;
  // Clear the DOM immediately; the secret is only used for this one request.
  el('credential-form').reset();
  el('credential-dialog').close();
  writeFlow(async()=>{
    set('write-result','Provisioning credentials on '+target.node+'…');
    const r=await operation({command:target.update_token?'update-credentials':'provision-credentials',...target,username,password});
    if(r.credential?.readiness!=='provisioned')throw Error('Credential provisioning unverified');
    set('write-result','Credentials '+(target.update_token?'updated':'provisioned')+' on '+target.node+(target.update_token?' — takes effect on the next mount.':' — automatic registration pending.'));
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
  el('share-edit-dialog').showModal();
}
el('share-edit-cancel').addEventListener('click',()=>el('share-edit-dialog').close());
el('share-edit-dialog').addEventListener('close',()=>{shareEditTarget=null;});
el('share-edit-credentials').addEventListener('click',()=>{
  if(!shareEditTarget)return;
  const {n,s}=shareEditTarget;
  el('share-edit-dialog').close();
  showCredentialDialog(n,s,s.registration==='present');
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
function statusOkay(rec){if(!rec||rec.state.status!=='succeeded')throw Error('Operation did not succeed; inspect state');return rec;}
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
    if(mode==='clustered'&&s.assignment==='unassigned')make('Assign to node',async()=>{
      if(!window.confirm('Assign desired share to '+n.node+'? Registration follows after credentials are provisioned.'))return;
      await operation({...base,command:'assign-node',policy:'on-demand'});
    });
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
  return wrap;
}
function options(select,items){
  const old=select.value;select.replaceChildren();
  for(const [id,name] of items){const o=document.createElement('option');o.value=id;o.textContent=name;select.append(o);}
  if([...select.options].some(o=>o.value===old))select.value=old;
}
function refreshAttachmentOptions(data){
  const current=(data.nodes??[]).filter(n=>n.current&&(data.mode==='standalone'||(data.mode==='clustered'&&clusterCatalog)));
  options(el('attach-node'),current.map(n=>[n.node,n.node]));
  const node=current.find(n=>n.node===el('attach-node').value);
  options(el('attach-share'),(node?.shares??[]).filter(s=>s.assignment==='assigned'&&Number.isInteger(s.desired_revision)).map(s=>[s.id,s.name??s.id]));
  el('create-attachment').querySelector('button').disabled=writeBusy||!el('attach-share').options.length;
}
el('attach-node').addEventListener('change',()=>{if(last)refreshAttachmentOptions(last);});
function attachmentActions(n,a,mode){
  const wrap=document.createElement('div');wrap.className='share-actions';
  if(!(mode==='standalone'||(mode==='clustered'&&clusterCatalog))||!n.current||a.owner_node!==n.node||!Number.isInteger(a.desired_revision)){
    wrap.textContent='Unavailable';return wrap;
  }
  const effects=mode==='standalone'||clusterEffects;
  const base={node:n.node,attachment_id:a.id,expected_revision:a.desired_revision};
  const verified=a.registration==='present';
  if(!verified){
    small(wrap,a.registration==='not-observed'?'Automatic registration pending':'Registration unverified');
    if(effects&&a.registration==='not-observed'){
      const b=document.createElement('button');b.className='secondary';b.textContent='Inspect registration';b.disabled=writeBusy;
      b.addEventListener('click',()=>writeFlow(()=>inspectRegistration(base,'prepare-attachment-action','attachment-register')));wrap.append(b);
    }
  }
  const policy=async(desired_attached,startup_enabled)=>{
    const r=await operation({...base,command:'set-attachment-policy',desired_attached,startup_enabled});
    return {...base,expected_revision:r.attachment.revision};
  };
  liveSwitch(wrap,'Attach',verified&&typeof a.configured==='boolean'?a.configured:null,effects&&verified,async enabled=>{
    if(!window.confirm((enabled?'Attach':'Detach')+' share for '+a.type+' '+a.vmid+'? Guest must be stopped.'))return;
    const next=await policy(enabled,enabled&&a.startup_enabled===true);
    if(!enabled&&a.service_enabled===true)await executeAction(next,'prepare-attachment-action','attachment-disable-startup');
    await executeAction(next,'prepare-attachment-action',enabled?'attachment-attach':'attachment-detach');
  });
  liveSwitch(wrap,'Startup',verified&&typeof a.service_enabled==='boolean'?a.service_enabled:null,
    effects&&verified&&(a.configured===true||a.service_enabled===true),async enabled=>{
      if(!window.confirm((enabled?'Enable':'Disable')+' attachment startup?'))return;
      const next=await policy(enabled||a.desired_attached===true,enabled);
      await executeAction(next,'prepare-attachment-action',enabled?'attachment-enable-startup':'attachment-disable-startup');
  });
  if(effects&&a.registration!=='conflict'&&a.configured!==true&&a.service_enabled!==true){
    const b=document.createElement('button');b.className='secondary';b.textContent='Remove attachment';b.disabled=writeBusy;
    b.addEventListener('click',()=>writeFlow(async()=>{
      if(!window.confirm('Remove this detached attachment definition?'))return;
      const next=a.desired_attached||a.startup_enabled?await policy(false,false):base;
      await executeAction(next,'prepare-attachment-action','attachment-remove');
    }));wrap.append(b);
  }
  return wrap;
}
el('create-attachment').addEventListener('submit',e=>{e.preventDefault();writeFlow(async()=>{
  if(!window.confirm('Create attachment definition? Registration is automatic; the guest device is not attached until requested.'))return;
  const attachment_id=[...crypto.getRandomValues(new Uint8Array(16))].map(v=>v.toString(16).padStart(2,'0')).join('');
  const r=await operation({command:'create-attachment',node:el('attach-node').value,share_id:el('attach-share').value,attachment_id,
    guest_type:el('attach-type').value,vmid:el('attach-vmid').value,subdir:el('attach-subdir').value,guest_path:el('attach-path').value});
  set('write-result','Attachment definition created: '+r.attachment.id);
  el('attach-vmid').value='';el('attach-subdir').value='';el('attach-path').value='';
});});
el('create-share').addEventListener('submit',e=>{e.preventDefault();writeFlow(async()=>{
  if(!window.confirm('Create share definition? Registration follows after credentials are provisioned. No mount will occur.'))return;
  const bytes=crypto.getRandomValues(new Uint8Array(16));
  const share_id=[...bytes].map(v=>v.toString(16).padStart(2,'0')).join('');
  const r=await operation({command:'create-share',node:el('create-node').value,share_id,name:el('create-name').value,server:el('create-server').value,policy:el('create-policy').value});
  set('write-result','Definition created: '+r.share.id+' — select Provision credentials on the share row before registration.');
  el('create-name').value='';el('create-server').value='';
});});
async function initialize(){
  try{const r=await fetch('/api/v1/health',{cache:'no-store'});const h=await r.json();
    writeEnabled=h.write_enabled===true;clusterCatalog=h.cluster_catalog_enabled===true;clusterEffects=clusterCatalog&&h.cluster_effects_enabled===true;
    el('write-panel').hidden=!writeEnabled;el('action-heading').hidden=!writeEnabled;el('attachment-action-heading').hidden=!writeEnabled;
    set('sidebar-mode',writeEnabled?'Share management':'Read-only dashboard');set('footer-mode',writeEnabled?'Live observations · Queued operations':'Live discovery only');
  }catch{}
  refresh(false);
}
initialize();
