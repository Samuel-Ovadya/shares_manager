'use strict';
const el=id=>document.getElementById(id);
const label=x=>x==null?'Unknown':String(x);
let pending=false, timer=null, configured=false, last=null;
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
  last=null;['node-count','share-count','mount-count','attachment-count'].forEach(x=>set(x,'—'));
  set('node-detail','Membership unverified');set('timestamp','No current observations');set('mode','No verified live inventory');
  rows('node-rows',[],5,message);rows('share-rows',[],6,message);rows('attachment-rows',[],6,message);
}
function render(data){
  last=data;
  const nodes=data.nodes??[],current=nodes.filter(n=>n.current),known=data.roster_verified;
  const complete=known&&data.current_node_count===data.expected_node_count&&current.every(n=>n.complete_for_absence===true);
  const shares=current.flatMap(n=>(n.shares??[]).filter(s=>s.registration==='present'));
  const attachments=current.flatMap(n=>(n.attachments??[]).filter(a=>a.ownership==='local'));
  set('mode',data.mode?data.mode+' · '+(data.kind==='extended'?'connectivity observation':'base observation'):'Membership unknown');
  set('node-count',known?data.current_node_count+' / '+data.expected_node_count:'—');
  set('node-detail',known?'Verified roster':'Membership unverified');
  set('share-count',current.length?(complete?'':'≥ ')+shares.length:'—');
  set('mount-count',current.length?(complete?'':'≥ ')+shares.filter(s=>s.mount_state==='matching').length:'—');
  set('attachment-count',current.length?(complete?'':'≥ ')+attachments.length:'—');
  set('timestamp','Snapshot '+time(data.generated_at));
  rows('node-rows',nodes.map(n=>[n.node,boolean(n.member_online,'Online','Offline'),n.current?pill('Current','good'):pill(n.error??'Unverified','warn'),time(n.observed_at),n.warning_count]),5,'No node evidence.');
  rows('share-rows',nodes.flatMap(n=>(n.shares??[]).map(s=>[s.name??s.id,n.node,s.mount_point,state(s.mount_state,n.current),n.current?boolean(s.service_enabled,'Enabled','Disabled'):pill('Unverified','warn'),n.current?boolean(s.nas_reachable,'Reachable','Unreachable'):pill('Unverified','warn')])),6,'No reported shares; absence is not established for unavailable nodes.');
  rows('attachment-rows',nodes.flatMap(n=>(n.attachments??[]).filter(a=>a.ownership!=='remote').map(a=>[(a.type??'Guest')+' '+label(a.vmid),a.owner_node??n.node,a.share_id,a.guest_path,n.current?boolean(a.configured,'Yes','No'):pill('Unverified','warn'),state(a.runtime,n.current)])),6,'No reported owner-local attachments.');
  set('notice',complete?'Current read-only inventory.': 'Partial or unverified inventory. Missing evidence is not absence.');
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
refresh(false);
