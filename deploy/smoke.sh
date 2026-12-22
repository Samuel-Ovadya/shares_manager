#!/usr/bin/env bash
# Real CT -> node API -> root broker -> queue worker. Metadata-only by default.
set -Eeuo pipefail
[[ $# == 3 || $# == 4 ]] || { echo 'Usage: smoke.sh CTID NODE ORIGIN [--write]'; exit 2; }
ct=$1 node=$2 origin=$3
mode=${4:-read}
[[ $mode == read || $mode == --write ]]
if [[ $mode == --write ]]; then
  echo 'Creates two disposable desired shares and queues a read-only preview. One share exercises native pmxcfs publication directly. Retains these records for inspection; does not register or mount a NAS share.'
  read -rp 'Type TEST: ' answer
  [[ $answer == TEST ]] || exit 1
  /usr/bin/python3 -B /opt/pveshare-api/cluster_transaction.py --check
  (
    cd /opt/pveshare-api
    /usr/bin/python3 -E -s -B - <<'PYCODE'
import secrets
import cluster_catalog as cc
import cluster_transaction as ct
import config_manager as cm
import web_write_broker as w
scope=cc.scope()
sid=secrets.token_hex(16)
rec=w.create_record({"share_id":sid,"name":"pveshare-native-"+sid[:8],"server":"nas.invalid","policy":"manual"},scope.node)
assert ct.transact({"command":"publish-share","node":scope.node,"candidate":rec,"expected_revision":0})["share"]==rec
changed=w.policy_record(rec,scope.node,"on-demand")
assert ct.transact({"command":"publish-share","node":scope.node,"candidate":changed,"expected_revision":1})["share"]==changed
assert cm.read_json(cm.DEFAULT_DIRECTORY/(sid+".json"))==changed
print("PASS: native pmxcfs publication and read-back; disposable share ID:",sid)
PYCODE
  )
fi
pct exec "$ct" -- node --input-type=module - "$node" "$origin" "$mode" <<'JS'
import assert from 'node:assert/strict';
import {randomBytes} from 'node:crypto';
const [node,origin,mode]=process.argv.slice(2);
const base='http://127.0.0.1:8080';
const headers={'X-PVEShare-UI':'1','Content-Type':'application/json',Origin:origin};
async function call(path,options={}){
  const r=await fetch(base+path,{...options,signal:AbortSignal.timeout(90000)});
  const body=await r.json();
  assert(r.ok && (path==='/api/v1/dashboard'||body.ok===true),JSON.stringify({status:r.status,error:body.error}));
  return body;
}
const op=async(message)=>call('/api/v1/ops',{method:'POST',headers,body:JSON.stringify({node,...message})});
let health;
for(let i=0;i<20;i++){try{health=await call('/api/v1/health');if(health.configured)break;}catch{} await new Promise(r=>setTimeout(r,1000));}
assert(health?.configured&&health.write_enabled);
const page=await fetch(base+'/');assert(page.ok);assert((await page.text()).includes('Share inventory'));
const dashboard=await call('/api/v1/dashboard',{headers});
assert(dashboard.nodes.some(n=>n.node===node && n.current), 'No verified current node observation');
assert(Array.isArray((await op({command:'catalog'})).shares));
const denied=await fetch(base+'/api/v1/ops',{method:'POST',headers:{...headers,Origin:'http://wrong.invalid'},body:JSON.stringify({node,command:'catalog'})});
assert.equal(denied.status,403);
console.log('PASS: WebApp, live observation, broker catalog and origin gate');
if(mode==='--write'){
  const id=randomBytes(16).toString('hex');
  console.log('Disposable share ID:',id);
  const created=await op({command:'create-share',share_id:id,name:'pveshare-smoke-'+id.slice(0,8),server:'nas.invalid',policy:'manual'});
  assert.equal(created.share.revision,1);
  const changed=await op({command:'set-policy',share_id:id,expected_revision:1,policy:'on-demand'});
  assert.equal(changed.share.revision,2);
  const p=await op({command:'prepare-preview',share_id:id,expected_revision:2});
  const rec=await op({command:'enqueue',request:p.request,approval_digest:p.approval_digest});
  let state;
  for(let i=0;i<60;i++){
    state=(await op({command:'get-operation',operation_id:rec.operation.request.operation_id})).operation.state;
    if(!['queued','running'].includes(state.status))break;
    await new Promise(r=>setTimeout(r,1000));
  }
  assert.equal(state.status,'succeeded',JSON.stringify(state));
  console.log('PASS: desired catalog creation/revision, durable queue and worker preview');
}
JS
