// Run inside the bootstrapped Alpine CT as pveshare-web, not root.
// Requires explicitly provisioned trusted endpoints and short-lived pilot certs.
import {readFileSync} from 'node:fs';
import assert from 'node:assert/strict';
import {validateConfig,requestNode,DemandCollector} from './node-client.mjs';

try {
  assert.notEqual(process.getuid(),0,'refusing root');
  const dir='/etc/pveshare-web/client-pilot';
  const config=validateConfig(JSON.parse(readFileSync(dir+'/nodes.json','utf8')));
  const tls={ca:readFileSync(dir+'/server-ca.crt'),cert:readFileSync(dir+'/backend.crt'),key:readFileSync(dir+'/backend.key')};
  assert.equal(config.nodes.length,1,'standalone pilot only');
  const endpoint=config.nodes[0];
  const collector=new DemandCollector(config,(e,k)=>requestNode(e,k,tls));
  await requestNode(endpoint,'health',tls);
  console.log('PASS: authenticated health');
  const base=collector.collect();
  assert.equal(base,collector.collect());
  const snapshot=await base;
  assert.equal(snapshot.mode,'standalone');
  assert.equal(snapshot.roster_verified,true);
  assert.equal(snapshot.current_node_count,1);
  assert.equal(snapshot.nodes[0].evidence.probes.connectivity_requested,false);
  console.log('PASS: coalesced base observation, verified standalone node and catalog');
  const extended=await collector.collect('extended');
  assert.equal(extended.current_node_count,1);
  assert.equal(extended.nodes[0].evidence.probes.connectivity_requested,true);
  assert.equal(extended.nodes[0].evidence.catalog_fingerprint,snapshot.nodes[0].evidence.catalog_fingerprint);
  assert.equal(extended.nodes[0].evidence.attachment_catalog.fingerprint,snapshot.nodes[0].evidence.attachment_catalog.fingerprint);
  console.log('PASS: explicit extended observation; matching catalog fingerprints');
  // Only the known endpoint, but incorrect configured identity. Fail closed.
  await assert.rejects(requestNode({...endpoint,node:'wrong-pilot-node'},'health',tls),{code:'invalid-response'});
  console.log('PASS: mismatched node identity rejected');
  console.log('PASS: standalone backend client pilot (no write or listener)');
} catch(e) {
  console.error('FAIL: '+(e.code??'pilot-check-failed'));
  process.exitCode=1;
}
