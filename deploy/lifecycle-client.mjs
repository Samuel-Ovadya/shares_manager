// Runs inside the WebApp CT. Credentials are provisioned on the host between phases.
import assert from 'node:assert/strict';
import {randomBytes} from 'node:crypto';
const [phase,node,origin,share_id,name,server,guest_type,vmid,guest_path]=process.argv.slice(2);
const base='http://127.0.0.1:8080';
const headers={'X-PVEShare-UI':'1','Content-Type':'application/json',Origin:origin};
const aid=randomBytes(16).toString('hex');
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
async function op(message){
  const r=await fetch(base+'/api/v1/ops',{method:'POST',headers,body:JSON.stringify({node,...message}),signal:AbortSignal.timeout(90000)});
  const data=await r.json();assert(r.ok&&data.ok===true,JSON.stringify({status:r.status,error:data.error}));
  return data;
}
async function submit(p){
  const {operation}=await op({command:'enqueue',request:p.request,approval_digest:p.approval_digest});
  for(let i=0;i<90;i++){
    const {operation:rec}=await op({command:'get-operation',operation_id:operation.request.operation_id});
    if(!['queued','running'].includes(rec.state.status)){
      console.log(rec.request.operation_type,rec.state.status,rec.state.result_code);
      assert.equal(rec.state.status,'succeeded',JSON.stringify({operation_id:rec.request.operation_id,result_code:rec.state.result_code}));
      return rec;
    }
    await sleep(2000);
  }
  throw Error('Pending or uncertain; inspect operation '+operation.request.operation_id);
}
let rev=1, ar=1;
const share=action=>submitRequest({command:'prepare-action',share_id,expected_revision:rev,action});
const attachment=action=>submitRequest({command:'prepare-attachment-action',attachment_id:aid,expected_revision:ar,action});
async function submitRequest(message){return submit(await op(message));}
async function policy(value){
  const r=await op({command:'set-policy',share_id,expected_revision:rev,policy:value});rev=r.share.revision;
  const preview=await submitRequest({command:'prepare-preview',share_id,expected_revision:rev});
  await submitRequest({command:'prepare-startup-apply',share_id,expected_revision:rev,preview_id:preview.request.operation_id});
}
async function attachmentPolicy(desired_attached,startup_enabled){
  const r=await op({command:'set-attachment-policy',attachment_id:aid,expected_revision:ar,desired_attached,startup_enabled});ar=r.attachment.revision;
}
if(phase==='create'){
  const r=await op({command:'create-share',share_id,name,server,policy:'on-demand'});
  assert.equal(r.share.id,share_id);console.log('Created disposable desired share',share_id);
}else if(phase==='cycle'){
  console.log('Disposable attachment ID:',aid);
  await share('share-register');
  await share('share-mount');
  await policy('always');
  const r=await op({command:'create-attachment',attachment_id:aid,share_id,guest_type,vmid,guest_path,subdir:''});
  assert.equal(r.attachment.id,aid);
  await attachment('attachment-register');
  await attachmentPolicy(true,false);
  await attachment('attachment-attach');
  await attachmentPolicy(true,true);
  await attachment('attachment-enable-startup');
  await attachmentPolicy(true,false);
  await attachment('attachment-disable-startup');
  await attachmentPolicy(false,false);
  await attachment('attachment-detach');
  await attachment('attachment-remove');
  await policy('on-demand');
  await share('share-unmount');
  await share('share-remove');
  console.log('PASS: register/mount/startup, guest register/attach/startup/detach/remove, unmount and local share removal. Desired share and queue evidence retained.');
}else throw Error('invalid phase');
