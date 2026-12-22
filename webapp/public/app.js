'use strict';
const el=id=>document.getElementById(id);
const label=x=>x==null?'Unknown':String(x);
let pending=false, timer=null, configured=false, last=null, writeEnabled=false, clusterCatalog=false, clusterEffects=false, writeBusy=false, credentialTarget=null;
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
  rows('share-rows',nodes.flatMap(n=>(n.shares??[]).map(s=>[s.name??s.id,n.node,s.mount_point,state(s.mount_state,n.current),n.current?boolean(s.service_enabled,'Enabled','Disabled'):pill('Unverified','warn'),n.current?boolean(s.nas_reachable,'Reachable','Unreachable'):pill('Unverified','warn'),...(writeEnabled?[shareActions(n,s,data.mode)]:[])])),writeEnabled?7:6,'No reported shares; absence is not established for unavailable nodes.');
  rows('attachment-rows',nodes.flatMap(n=>(n.attachments??[]).filter(a=>a.ownership!=='remote').map(a=>[(a.type??'Guest')+' '+label(a.vmid),a.owner_node??n.node,a.share_id,a.guest_path,n.current?boolean(a.configured,'Yes','No'):pill('Unverified','warn'),state(a.runtime,n.current),n.current?boolean(a.desired_attached,'Attached','Detached'):pill('Unverified','warn'),n.current?label(a.service_enabled===null?'Unknown':a.service_enabled?'Enabled':'Disabled')+' / desired '+label(a.startup_enabled===null?'Unknown':a.startup_enabled?'Enabled':'Disabled'):'Unverified',...(writeEnabled?[attachmentActions(n,a,data.mode)]:[])])),writeEnabled?9:8,'No reported owner-local attachments.');
  set('notice',complete?'Current node inventory.': 'Partial or unverified inventory. Missing evidence is not absence.');
  el('notice').className='notice '+(complete?'ok':'warn');
}
function schedule(){
  clearTimeout(timer);timer=null;
  if(configured&&!document.hidden)timer=setTimeout(()=>refresh(false),30000);
}
async function refresh(extended=false){
  if(pending)return;
  pending=true;clearTimeout(timer);el('refresh').disabled=true;el('extended').disabled=true;
  if(last){clear('Refreshing observations…');}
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
  }finally{pending=false;el('refresh').disabled=false;el('extended').disabled=!configured;schedule();}
}
el('refresh').addEventListener('click',()=>refresh(false));
el('extended').addEventListener('click',()=>refresh(true));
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
async function approved(node,prepared){
  const r=prepared.request;
  const startup=r.approval?.snapshot?.state;
  const removal=r.operation_type==='share-remove'?'\nRemoves local registration and associated local credentials after dependency checks; keeps the desired catalog definition.':'';
  const detail=startup?'\nStartup: '+startup.current_startup+' → '+startup.desired_startup+'\nMount stays unchanged.':'';
  if(!window.confirm('Submit '+r.operation_type+' for '+(r.scope.attachment_id??r.scope.share_id)+' on '+node+'?'+detail+removal))return null;
  const {operation:rec}=await operation({command:'enqueue',node,request:r,approval_digest:prepared.approval_digest});
  return awaitOperation(node,rec.request.operation_id);
}
async function writeFlow(fn){
  if(writeBusy)return;writeBusy=true;
  document.querySelectorAll('#create-share button,#create-attachment button,.share-actions button').forEach(b=>b.disabled=true);
  try{await fn();}catch(e){set('write-result',e.message+' — refresh and inspect before retrying.');}
  finally{writeBusy=false;if(!document.hidden)refresh(false);}
}
function showCredentialDialog(n,s){
  if(writeBusy||el('credential-dialog').open)return;
  credentialTarget={node:n.node,share_id:s.id,expected_revision:s.desired_revision};
  el('credential-form').reset();
  set('credential-target',(s.name??s.id)+' · '+n.node);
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
    const r=await operation({command:'provision-credentials',...target,username,password});
    if(r.credential?.readiness!=='provisioned')throw Error('Credential provisioning unverified');
    set('write-result','Credentials provisioned on '+target.node+' — registration is now available after refresh.');
  });
});
function shareActions(n,s,mode){
  const wrap=document.createElement('div');wrap.className='share-actions';
  if(!n.current||!Number.isInteger(s.desired_revision)||!(mode==='standalone'||(mode==='clustered'&&clusterCatalog))){wrap.textContent='Unavailable';return wrap;}
  const make=(caption,fn)=>{const b=document.createElement('button');b.className='secondary';b.textContent=caption;b.disabled=writeBusy;b.addEventListener('click',()=>writeFlow(fn));wrap.append(b);};
  const base={node:n.node,share_id:s.id,expected_revision:s.desired_revision};
  const action=kind=>async()=>{const prep=await operation({...base,command:'prepare-action',action:kind});await approved(n.node,prep);};
  if(s.assignment!=='assigned'){
    if(mode==='clustered'&&s.assignment==='unassigned')make('Assign to node',async()=>{
      if(!window.confirm('Assign desired share to '+n.node+'? No mount or registration will occur.'))return;
      await operation({...base,command:'assign-node',policy:'on-demand'});
    });
    if(!wrap.childNodes.length)wrap.textContent='Unavailable';
    return wrap;
  }
  if((mode==='standalone'||clusterEffects)&&s.registration==='absent'){
    if(s.credential_readiness==='provisioned')make('Register',action('share-register'));
    else if(s.credential_readiness==='missing'){
      const b=document.createElement('button');b.className='secondary';b.textContent='Provision credentials';b.disabled=writeBusy;
      b.addEventListener('click',()=>showCredentialDialog(n,s));wrap.append(b);
    }
    else{const p=document.createElement('small');p.textContent='Credential state requires local review';wrap.append(p);}
  }
  if((mode==='standalone'||clusterEffects)&&s.registration==='present'&&s.identity_matches===true){
    if(s.mount_state==='matching')make('Unmount',action('share-unmount'));
    if(s.mount_state==='absent'){make('Mount',action('share-mount'));if(s.service_enabled===false)make('Remove registration',action('share-remove'));}
  }
  if(mode==='clustered')make('Preview reconciliation',async()=>approved(n.node,await operation({...base,command:'prepare-preview'})));
  make(s.mount_policy==='always'?'Set on-demand':'Set always',async()=>{
    const policy=s.mount_policy==='always'?'on-demand':'always';
    if(!window.confirm('Change desired policy to '+policy+'? This does not change the active mount or startup service.'))return;
    await operation({...base,command:'set-policy',policy});
    set('write-result',(mode==='standalone'||clusterEffects)?'Desired policy saved. Use Apply startup after refresh to reconcile the unit.':'Cluster desired policy saved. Runtime application is not enabled.');
  });
  if((mode==='standalone'||clusterEffects)&&s.registration==='present'&&s.mount_state==='matching'&&s.identity_matches===true)make('Apply startup',async()=>{
    const preview=await approved(n.node,await operation({...base,command:'prepare-preview'}));
    if(!preview||preview.state.status!=='succeeded')return;
    const apply=await operation({...base,command:'prepare-startup-apply',preview_id:preview.request.operation_id});
    await approved(n.node,apply);
  });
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
  const make=(caption,fn)=>{const b=document.createElement('button');b.className='secondary';b.textContent=caption;b.disabled=writeBusy;b.addEventListener('click',()=>writeFlow(fn));wrap.append(b);};
  const base={node:n.node,attachment_id:a.id,expected_revision:a.desired_revision};
  const queue=action=>async()=>approved(n.node,await operation({...base,command:'prepare-attachment-action',action}));
  const policy=(desired_attached,startup_enabled)=>async()=>{
    if(!window.confirm('Save desired attachment policy? Guest configuration and services change only through an explicit action.'))return;
    await operation({...base,command:'set-attachment-policy',desired_attached,startup_enabled});
    set('write-result',(mode==='standalone'||clusterEffects)?'Attachment policy saved. Refresh and apply the requested action.':'Cluster attachment policy saved. Runtime application is not enabled.');
  };
  if((mode==='standalone'||clusterEffects)&&a.registration==='not-observed')make('Register',queue('attachment-register'));
  if((mode==='standalone'||clusterEffects)&&a.registration==='present'){
    if(a.configured===false&&a.desired_attached===true)make('Attach (stopped guest)',queue('attachment-attach'));
    if(a.configured===true&&a.desired_attached===false&&a.startup_enabled===false&&a.service_enabled===false)make('Detach (stopped guest)',queue('attachment-detach'));
    if(a.startup_enabled===true&&a.service_enabled===false)make('Apply startup enable',queue('attachment-enable-startup'));
    if(a.startup_enabled===false&&a.service_enabled===true)make('Apply startup disable',queue('attachment-disable-startup'));
  }
  if(a.registration!=='conflict'){
    if(a.desired_attached===false)make('Desire attached',policy(true,false));
    if(a.desired_attached===true)make('Desire detached',policy(false,false));
    if(a.desired_attached===true)make(a.startup_enabled?'Desire startup disabled':'Desire startup enabled',policy(true,!a.startup_enabled));
    if((mode==='standalone'||clusterEffects)&&a.desired_attached===false&&a.startup_enabled===false&&(a.registration==='not-observed'||(a.configured===false&&a.service_enabled===false)))make('Remove attachment',queue('attachment-remove'));
  }
  return wrap;
}
el('create-attachment').addEventListener('submit',e=>{e.preventDefault();writeFlow(async()=>{
  if(!window.confirm('Create attachment definition only? The guest configuration will stay unchanged.'))return;
  const attachment_id=[...crypto.getRandomValues(new Uint8Array(16))].map(v=>v.toString(16).padStart(2,'0')).join('');
  const r=await operation({command:'create-attachment',node:el('attach-node').value,share_id:el('attach-share').value,attachment_id,
    guest_type:el('attach-type').value,vmid:el('attach-vmid').value,subdir:el('attach-subdir').value,guest_path:el('attach-path').value});
  set('write-result','Attachment definition created: '+r.attachment.id);
  el('attach-vmid').value='';el('attach-subdir').value='';el('attach-path').value='';
});});
el('create-share').addEventListener('submit',e=>{e.preventDefault();writeFlow(async()=>{
  if(!window.confirm('Create a share definition only? No mount or registration will occur.'))return;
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
