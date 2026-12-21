// Run as the unprivileged WebApp user inside its CT, against the actual service.
import assert from 'node:assert/strict';
import {getuid} from 'node:process';
const url='http://127.0.0.1:8080';
const headers={'X-PVEShare-UI':'1'};
try {
  assert.notEqual(getuid(),0,'run as the service user');
  const health=await fetch(url+'/api/v1/health',{signal:AbortSignal.timeout(5000)});
  assert.equal(health.status,200);
  const h=await health.json();
  assert.equal(h.ok,true);assert.equal(h.read_only,true);
  assert.equal(h.configured,true,'node source not configured');
  const html=await fetch(url+'/',{signal:AbortSignal.timeout(5000)});
  assert.equal(html.status,200);assert.match(await html.text(),/Share inventory/);
  const denied=await fetch(url+'/api/v1/dashboard',{method:'POST',headers,signal:AbortSignal.timeout(5000)});
  assert.equal(denied.status,405);
  for(const kind of ['base','extended']){
    const response=await fetch(url+'/api/v1/dashboard'+(kind==='extended'?'?extended=true':''),{headers,signal:AbortSignal.timeout(100000)});
    assert.equal(response.status,200);
    const data=await response.json();
    assert.equal(data.kind,kind);assert.equal(data.mode,'standalone');assert.equal(data.roster_verified,true);
    assert.equal(data.expected_node_count,1);assert.equal(data.current_node_count,1);
    assert.equal(data.nodes.length,1);
    const node=data.nodes[0];assert.equal(node.current,true);
    assert.ok(Array.isArray(node.shares)&&Array.isArray(node.attachments));
    assert.ok(node.shares.some(row=>row.mount_state==='matching'),'need a matching mount for this pilot');
    assert.ok(!Object.hasOwn(node,'evidence'),'browser must not receive raw observer evidence');
    console.log('PASS: WebApp '+kind+' current observation, actual share and attachment arrays');
  }
  console.log('PASS: read-only WebApp connected to real standalone node');
} catch (e) {console.error('FAIL: '+e.message);process.exitCode=1;}
