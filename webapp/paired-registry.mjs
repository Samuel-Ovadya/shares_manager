// Optional enrollment registry layered over immutable, root-paired anchor trust.
// Only an authenticated browser operator can invite; only bearer invites can redeem.
import {readFileSync,writeFileSync,renameSync,unlinkSync,openSync,closeSync,fstatSync,fsyncSync,constants,lstatSync} from 'node:fs';
import {resolve,dirname} from 'node:path';
import {isIP} from 'node:net';
import {X509Certificate,randomBytes,createHash,verify} from 'node:crypto';
import {DemandCollector,loadPairedTrust,requestPairedNode,validateConfig} from './node-client.mjs';
const NODE=/^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$/, HEX=/^[a-f0-9]{64}$/;
const obj=x=>x!==null&&typeof x==='object'&&!Array.isArray(x);
const exact=(x,keys)=>obj(x)&&Object.keys(x).sort().join(',')===keys;
const fail=(message,status=400)=>{throw Object.assign(Error(message),{status});};
const digest=x=>createHash('sha256').update(x).digest('hex');
const MAX_RETIRED=1024;
const keyDigest=id=>digest(new X509Certificate(id.ca).publicKey.export({type:'spki',format:'der'}));
const retiredMatch=(id,history)=>{const key=keyDigest(id),token=digest(id.token);return history.some(r=>r.key===key||r.token_hash===token);};
function addRetired(history,node,ids){
  const next=[...history];
  for(const id of ids){const key=keyDigest(id),token_hash=digest(id.token);if(!next.some(r=>r.node===node&&r.key===key&&r.token_hash===token_hash))next.push({node,key,token_hash});}
  if(next.length>MAX_RETIRED)fail('retired-history-full',409);
  return next;
}
const ipv4=s=>typeof s==='string'&&isIP(s)===4?s.split('.').reduce((a,b)=>(a*256+Number(b))>>>0,0):null;
const within=(ip,base,bits)=>Math.floor(ip/2**(32-bits))===Math.floor(base/2**(32-bits));
const privateIP=ip=>ip!==null&&[[0x0a000000,8],[0xac100000,12],[0xc0a80000,16]].some(([n,b])=>within(ip,n,b));
function range(s){
  if(typeof s!=='string'||!/^\d+\.\d+\.\d+\.\d+\/(?:1[6-9]|2\d|3[0-2])$/.test(s))fail('invalid-node-enrollment-network');
  const [h,b]=s.split('/'),ip=ipv4(h),bits=Number(b);
  if(!privateIP(ip)||ip%2**(32-bits)!==0)fail('invalid-node-enrollment-network');
  return [ip,bits];
}
function protectedRead(path,uid,mask,max){
  const fd=openSync(path,constants.O_RDONLY|constants.O_NOFOLLOW|constants.O_NONBLOCK);
  try{
    const st=fstatSync(fd);
    if(!st.isFile()||st.uid!==uid||st.mode&mask||st.nlink!==1||st.size>max)fail('unsafe-enrollment-file',503);
    return JSON.parse(readFileSync(fd,'utf8'));
  }finally{closeSync(fd);}
}
function save(path,rows,addresses,identities,pending,retired){
  const tmp=path+'.'+randomBytes(16).toString('hex')+'.tmp';
  try{writeFileSync(tmp,JSON.stringify({schema_version:4,nodes:rows,addresses,identities,pending,retired})+'\n',{flag:'wx',mode:0o600,flush:true});renameSync(tmp,path);const dir=openSync(dirname(path),constants.O_RDONLY|constants.O_DIRECTORY);try{fsyncSync(dir);}finally{closeSync(dir);}}
  finally{try{unlinkSync(tmp);}catch(e){if(e.code!=='ENOENT')throw e;}}
}
function identity(row){
  if(typeof row.certificate!=='string'||row.certificate.length>8192||typeof row.token!=='string'||!HEX.test(row.token))fail('invalid-node-identity');
  let cert;
  try{
    cert=new X509Certificate(row.certificate);
    if(cert.ca||!cert.checkHost('pveshare-node.invalid',{subject:'never'})||!cert.verify(cert.publicKey))throw Error();
  }catch{fail('invalid-node-certificate');}
  return Object.freeze({ca:cert.toString(),fingerprint:cert.fingerprint256,token:row.token});
}
function sameRoster(a,b){
  return a.mode==='clustered'&&b.mode==='clustered'&&a.membership.quorate&&b.membership.quorate&&
    Object.keys(a.membership.nodes).length===Object.keys(b.membership.nodes).length&&
    Object.entries(a.membership.nodes).every(([n,v])=>Object.hasOwn(b.membership.nodes,n)&&b.membership.nodes[n]===v);
}
export function loadPairedRegistry(configDir='/etc/pveshare-web',stateDir='/var/lib/pveshare-web',{requestNode=requestPairedNode}={}){
  const setup=protectedRead(resolve(configDir,'node-enrollment.json'),0,0o022,8192);
  if(!exact(setup,'allowed_cidrs,endpoint,schema_version')||setup.schema_version!==1||typeof setup.endpoint!=='string'||
     !Array.isArray(setup.allowed_cidrs)||setup.allowed_cidrs.length>8)fail('invalid-node-enrollment-setup');
  const url=new URL(setup.endpoint);
  if(url.protocol!=='https:'||url.origin!==setup.endpoint)fail('invalid-node-enrollment-endpoint');
  const ranges=setup.allowed_cidrs.map(range);
  const allowed=host=>privateIP(ipv4(host))&&(!ranges.length||ranges.some(([n,b])=>within(ipv4(host),n,b)));
  const raw=protectedRead(resolve(configDir,'nodes.json'),0,0o022,65536);
  if(raw.transport!=='paired-https'||raw.enable_writes!==true||raw.registration?.enabled===true)fail('paired-write-transport-required');
  const fixed=validateConfig(raw),fixedTrust=loadPairedTrust(configDir,fixed.nodes);
  const state=lstatSync(stateDir);
  if(!state.isDirectory()||state.uid!==process.getuid()||state.mode&0o077)fail('unsafe-node-enrollment-state');
  const path=resolve(stateDir,'paired-registered-nodes.json');
  let rows=[],addresses=[],identities=[],pending=null,retired=[];
  try{
    const d=protectedRead(path,process.getuid(),0o077,512*1024);
    if(!obj(d)||!Array.isArray(d.nodes)||d.nodes.length>8)fail('invalid-paired-registry');
    if(d.schema_version===1&&exact(d,'nodes,schema_version'))addresses=[];
    else if(d.schema_version===2&&exact(d,'addresses,nodes,schema_version')&&Array.isArray(d.addresses)&&d.addresses.length<=8)addresses=d.addresses;
    else if(d.schema_version===3&&exact(d,'addresses,identities,nodes,pending,schema_version')&&Array.isArray(d.addresses)&&d.addresses.length<=8&&Array.isArray(d.identities)&&d.identities.length<=8){addresses=d.addresses;identities=d.identities;pending=d.pending;}
    else if(d.schema_version===4&&exact(d,'addresses,identities,nodes,pending,retired,schema_version')&&Array.isArray(d.addresses)&&d.addresses.length<=8&&Array.isArray(d.identities)&&d.identities.length<=8&&Array.isArray(d.retired)&&d.retired.length<=MAX_RETIRED){addresses=d.addresses;identities=d.identities;pending=d.pending;retired=d.retired;}
    else fail('invalid-paired-registry');
    rows=d.nodes;
  }catch(e){if(e.code!=='ENOENT')throw e;}
  for(const row of retired)if(!exact(row,'key,node,token_hash')||typeof row.node!=='string'||!NODE.test(row.node)||typeof row.key!=='string'||!HEX.test(row.key)||typeof row.token_hash!=='string'||!HEX.test(row.token_hash))fail('invalid-retired-history');
  // Migrate the original credential of previously rotated nodes, where available.
  for(const row of identities){
    const initial=fixedTrust.get(row.node)??(rows.find(r=>r.node===row.node)?identity(rows.find(r=>r.node===row.node)):null);
    if(initial)retired=addRetired(retired,row.node,[initial]);
  }
  function build(candidate,overrides=addresses,replacements=identities,history=retired){
    const trust=new Map(fixedTrust);
    const endpoints=[...fixed.nodes];
    for(const row of candidate){
      if(!exact(row,'certificate,host,node,port,token')||typeof row.node!=='string'||!NODE.test(row.node)||row.port!==9080||!privateIP(ipv4(row.host))||trust.has(row.node))fail('invalid-paired-registry');
      const id=identity(row);
      trust.set(row.node,id);
      endpoints.push({node:row.node,host:row.host,port:row.port});
    }
    const replaced=new Set();
    for(const row of replacements){
      if(!exact(row,'certificate,node,receipt,token')||!trust.has(row.node)||replaced.has(row.node)||typeof row.receipt!=='string'||!HEX.test(row.receipt))fail('invalid-rotation-state');
      replaced.add(row.node);trust.set(row.node,identity(row));
    }
    const ids=[...trust.values()];
    if(new Set(ids.map(keyDigest)).size!==ids.length||new Set(ids.map(x=>x.token)).size!==ids.length)fail('duplicate-node-trust');
    if(ids.some(id=>retiredMatch(id,history)))fail('retired-node-identity',409);
    const changed=new Map();
    for(const a of overrides){
      if(!exact(a,'host,node')||typeof a.node!=='string'||!trust.has(a.node)||changed.has(a.node)||!allowed(a.host))fail('invalid-address-override');
      changed.set(a.node,a.host);
    }
    const effective=endpoints.map(n=>changed.has(n.node)?{...n,host:changed.get(n.node)}:n);
    if(effective.some(n=>!fixedTrust.has(n.node)&&!allowed(n.host)))fail('dynamic-node-address-outside-policy');
    if(new Set(effective.map(n=>n.host)).size!==effective.length)fail('duplicate-node-address');
    const config=validateConfig({anchor:fixed.anchor,nodes:effective});
    const snapshot={config,trust,collector:null};
    snapshot.collector=new DemandCollector(config,(e,k)=>{
      if(current!==snapshot)fail('registry-changed',409);
      return requestNode(e,k,trust.get(e.node));
    });
    return snapshot;
  }
  let current=build(rows),busy=false,writeEvidence=new Map();
  const tickets=new Map(), challenges=new Map(), ttl=10*60*1000;
  let rotationInvite=null;
  function checkPending(p,c,history=retired){
    if(p===null)return;
    if(!exact(p,'certificate,node,receipt,token')||!c.trust.has(p.node)||typeof p.receipt!=='string'||!HEX.test(p.receipt))fail('invalid-rotation-state');
    const id=identity(p);
    if(retiredMatch(id,history))fail('retired-node-identity',409);
    if([...c.trust.values()].some(x=>keyDigest(x)===keyDigest(id)||x.token===id.token))fail('duplicate-node-trust');
    if(new X509Certificate(c.trust.get(p.node).ca).publicKey.equals(new X509Certificate(id.ca).publicKey))fail('rotation-requires-new-key');
  }
  checkPending(pending,current);
  const challengeTtl=60000;
  function sweepChallenges(){const now=Date.now();for(const [n,c] of challenges)if(c.until<=now)challenges.delete(n);}
  function sweep(){const now=Date.now();for(const [key,t] of tickets)if(t.until<=now)tickets.delete(key);}
  function revokeTickets(node){for(const [key,t] of tickets)if(t.node===node)tickets.delete(key);}
  function replace(next,overrides=addresses,replacements=identities,staged=pending,history=retired){
    const candidate=build(next,overrides,replacements,history);checkPending(staged,candidate,history);
    save(path,next,overrides,replacements,staged,history);rows=next;addresses=overrides;identities=replacements;pending=staged;retired=history;current=candidate;writeEvidence=new Map();
  }
  const rotationKey=header=>{if(typeof header!=='string'||!/^Bearer [0-9a-f]{64}$/.test(header))fail('invalid-rotation-invitation',401);return digest(header.slice(7));};
  async function anchorEvidence(node){
    let a;
    try{a=await requestNode(current.config.nodes.find(n=>n.node===fixed.anchor),'base',current.trust.get(fixed.anchor),{timeoutMs:12000});}
    catch{fail('anchor-unavailable',503);}
    if(a.mode!=='clustered'||!a.membership.quorate||!Object.hasOwn(a.membership.nodes,node)||a.membership.nodes[node]!==true)fail('node-not-in-current-quorate-roster',409);
    return a;
  }
  return {
    getConfig:()=>({anchor:current.config.anchor,nodes:current.config.nodes.filter(n=>fixedTrust.has(n.node)||(writeEvidence.get(n.node)??0)>Date.now())}),
    // Guest reads have their own native quorum/owner/identity checks in the
    // root reader. No dashboard observation or cached desired state is needed.
    // Return a single registry snapshot (endpoint and pin together).
    getGuestTarget(node){
      const endpoint=current.config.nodes.find(n=>n.node===node);
      const identity=current.trust.get(node);
      return endpoint&&identity?{endpoint,identity}:null;
    },
    getIdentity:node=>current.trust.get(node),
    isConfigured:()=>true,
    async collect(kind){
      const snapshot=current;
      try{
        const d=await snapshot.collector.collect(kind);
        if(snapshot===current){
          const next=new Map(),anchor=d.nodes.find(n=>n.node===fixed.anchor);
          if(d.roster_verified&&d.mode==='clustered'&&anchor?.current){
            for(const n of d.nodes)if(n.current&&n.evidence&&anchor.evidence)
              next.set(n.node,Math.min(Date.parse(n.evidence.observed_at),Date.parse(anchor.evidence.observed_at))+90000);
          }
          writeEvidence=next;
        }
        if(snapshot!==current)fail('registry-changed',409);
        return d;
      }catch(e){if(snapshot===current)writeEvidence=new Map();throw e;}
    },
    status(node){
      sweep();
      return {state:fixedTrust.has(node)?'paired':current.trust.has(node)?'enrolled':[...tickets.values()].some(t=>t.node===node)?'pending':retired.some(r=>r.node===node)?'revoked':'not-enrolled',
        rotation_pending:pending?.node===node,rotation_invited:rotationInvite?.node===node&&rotationInvite.until>Date.now(),managed:rows.some(r=>r.node===node),host:current.config.nodes.find(n=>n.node===node)?.host??null,
        ...(current.trust.has(node)?{endpoint:setup.endpoint}:{})};
    },
    async admin(m){
      if(!obj(m)||typeof m.node!=='string'||!NODE.test(m.node)||!['invite','cancel','revoke','rotate','cancel-rotation'].includes(m.action)||
        !exact(m,m.action==='invite'?'action,host,node':'action,node'))fail('invalid-node-enrollment-action');
      if(busy)fail('enrollment-busy',429);
      busy=true;
      try{
        sweep();
        if(m.action==='rotate'){
          if(!current.trust.has(m.node)||pending)fail('rotation-unavailable',409);
          if(retired.length>=MAX_RETIRED-24)fail('retired-history-full',409);
          const token=randomBytes(32).toString('hex'),until=Date.now()+ttl;
          rotationInvite={node:m.node,receipt:digest(token),until};
          return {ok:true,token,endpoint:setup.endpoint,expires_at:new Date(until).toISOString()};
        }
        if(m.action==='cancel-rotation'){
          // Staged transactions are intentionally not cancelled remotely:
          // a concurrent node cutover could otherwise strand the node.
          if(pending?.node===m.node)fail('staged-rotation-must-resume',409);
          if(rotationInvite?.node===m.node)rotationInvite=null;
          return {ok:true};
        }
        if(m.action==='cancel'){revokeTickets(m.node);return {ok:true};}
        if(m.action==='revoke'){
          // Revocation is allowed even during a staged rotation: neither
          // candidate nor old identity may be trusted again after revocation.
          const row=rows.find(r=>r.node===m.node);
          if(!row)fail('not-managed-enrollment',409);
          const staged=pending?.node===m.node;
          const retiredIds=[identity(row),current.trust.get(m.node),...(staged?[identity(pending)]:[])];
          const nextHistory=addRetired(retired,m.node,retiredIds);
          replace(rows.filter(r=>r.node!==m.node),addresses.filter(a=>a.node!==m.node),identities.filter(a=>a.node!==m.node),staged?null:pending,nextHistory);
          if(rotationInvite?.node===m.node)rotationInvite=null;revokeTickets(m.node);challenges.delete(m.node);return {ok:true};
        }
        if(pending)fail('rotation-pending',409);
        if(retired.length>=MAX_RETIRED-24)fail('retired-history-full',409);
        if(current.trust.has(m.node)||current.config.nodes.length>=8||!allowed(m.host)||
           current.config.nodes.some(n=>n.host===m.host))fail('enrollment-target-not-allowed',409);
        await anchorEvidence(m.node);
        // One outstanding invitation per member and endpoint, bounded globally.
        if([...tickets.values()].some(t=>t.node!==m.node&&t.host===m.host))fail('endpoint-already-invited',409);
        revokeTickets(m.node);
        if(tickets.size>=8-current.config.nodes.length)fail('enrollment-limit',409);
        const token=randomBytes(32).toString('hex'),until=Date.now()+ttl;
        tickets.set(digest(token),{node:m.node,host:m.host,until});
        return {ok:true,token,endpoint:setup.endpoint,expires_at:new Date(until).toISOString()};
      }finally{busy=false;}
    },
    addressChallenge(m){
      if(!exact(m,'node')||typeof m.node!=='string'||!NODE.test(m.node))fail('invalid-address-challenge');
      sweepChallenges();
      // Unknown identities receive disposable nonces, never stored.
      if(!current.trust.has(m.node))return {ok:true,nonce:randomBytes(32).toString('hex')};
      let c=challenges.get(m.node);
      if(!c){c={nonce:randomBytes(32).toString('hex'),until:Date.now()+challengeTtl};challenges.set(m.node,c);}
      return {ok:true,nonce:c.nonce};
    },
    async announceAddress(m){
      if(!exact(m,'host,node,nonce,signature')||typeof m.node!=='string'||!NODE.test(m.node)||
         typeof m.nonce!=='string'||!HEX.test(m.nonce)||typeof m.signature!=='string'||
         !/^(?:[0-9a-f]{2}){64,1024}$/.test(m.signature)||!allowed(m.host))fail('invalid-address-announcement');
      sweepChallenges();
      const c=challenges.get(m.node),id=current.trust.get(m.node),old=current.config.nodes.find(n=>n.node===m.node);
      if(!c||c.nonce!==m.nonce||!id||!old)fail('invalid-address-proof',401);
      const signed=['pveshare-node-address-v1',setup.endpoint,m.node,m.host,m.nonce,''].join('\n');
      let valid=false;
      try{valid=verify('sha256',Buffer.from(signed,'utf8'),new X509Certificate(id.ca).publicKey,Buffer.from(m.signature,'hex'));}
      catch{}
      if(!valid)fail('invalid-address-proof',401);
      if(pending)fail('rotation-pending',409);
      if(busy)fail('enrollment-busy',429);
      busy=true;challenges.delete(m.node); // consume verified proof before any network access
      try{
        if(old.host===m.host)return {ok:true,node:m.node,host:m.host,changed:false};
        sweep();
        if(current.config.nodes.some(n=>n.node!==m.node&&n.host===m.host)||
           [...tickets.values()].some(t=>t.node!==m.node&&t.host===m.host))fail('address-already-in-use',409);
        const next=[...addresses.filter(a=>a.node!==m.node),{node:m.node,host:m.host}];
        build(rows,next); // validate destination and uniqueness before dialing
        let candidate;
        try{candidate=await requestNode({...old,host:m.host},'base',id,{timeoutMs:12000});}
        catch{fail('node-identity-unverified-at-new-address',409);}
        if(m.node===fixed.anchor){
          // The anchor's existing key is the trust root; permit standalone only
          // when there are no other enrolled/configured nodes.
          if(!(candidate.mode==='standalone'&&current.config.nodes.length===1)&&
             !(candidate.mode==='clustered'&&candidate.membership.quorate&&candidate.membership.nodes[m.node]===true))fail('anchor-membership-unverified',409);
        }else{
          const anchor=await anchorEvidence(m.node);
          if(!sameRoster(anchor,candidate)||anchor.catalog_fingerprint!==candidate.catalog_fingerprint||
             anchor.attachment_catalog.fingerprint!==candidate.attachment_catalog.fingerprint)fail('node-cluster-evidence-mismatch',409);
        }
        replace(rows,next);return {ok:true,node:m.node,host:m.host,changed:true};
      }finally{busy=false;}
    },
    async stageRotation(header,m){
      const receipt=rotationKey(header);
      if(!exact(m,'certificate,node,signature,token')||typeof m.node!=='string'||!NODE.test(m.node)||
         typeof m.signature!=='string'||!/^(?:[0-9a-f]{2}){64,1024}$/.test(m.signature))fail('invalid-rotation-proof');
      if(busy)fail('enrollment-busy',429);
      if(pending){
        if(pending.node===m.node&&pending.receipt===receipt&&pending.certificate===identity(m).ca&&pending.token===m.token)return {ok:true,node:m.node,staged:true};
        fail('rotation-pending',409);
      }
      if(!rotationInvite||rotationInvite.node!==m.node||rotationInvite.receipt!==receipt||rotationInvite.until<=Date.now())fail('invalid-rotation-invitation',401);
      const old=current.trust.get(m.node),endpoint=current.config.nodes.find(n=>n.node===m.node);
      if(!old||!endpoint)fail('invalid-rotation-invitation',401);
      const id=identity(m);
      const signed=['pveshare-node-rotation-v1',setup.endpoint,m.node,header.slice(7),digest(m.certificate),digest(m.token),''].join('\n');
      let valid=false;
      try{valid=verify('sha256',Buffer.from(signed,'utf8'),new X509Certificate(old.ca).publicKey,Buffer.from(m.signature,'hex'));}catch{}
      if(!valid)fail('invalid-rotation-proof',401);
      const staged={node:m.node,certificate:id.ca,token:id.token,receipt};
      checkPending(staged,current);
      busy=true;
      try{
        try{await requestNode(endpoint,'base',old,{timeoutMs:12000});}catch{fail('old-node-identity-unverified',409);}
        replace(rows,addresses,identities,staged);rotationInvite=null;challenges.delete(m.node);
        return {ok:true,node:m.node,staged:true};
      }finally{busy=false;}
    },
    async commitRotation(header,m){
      const receipt=rotationKey(header);
      if(!exact(m,'node')||typeof m.node!=='string'||!NODE.test(m.node))fail('invalid-rotation-request');
      if(busy)fail('enrollment-busy',429);
      if(identities.some(x=>x.node===m.node&&x.receipt===receipt))return {ok:true,node:m.node,rotated:true};
      if(!pending||pending.node!==m.node||pending.receipt!==receipt)fail('invalid-rotation-invitation',401);
      const next=[...identities.filter(x=>x.node!==m.node),pending],id=identity(pending),endpoint=current.config.nodes.find(n=>n.node===m.node);
      const nextHistory=addRetired(retired,m.node,[current.trust.get(m.node)]);
      build(rows,addresses,next,nextHistory);
      busy=true;
      try{
        let candidate;
        try{candidate=await requestNode(endpoint,'base',id,{timeoutMs:12000});}catch{fail('replacement-node-identity-unverified',409);}
        if(m.node===fixed.anchor){
          if(!(candidate.mode==='standalone'&&current.config.nodes.length===1)&&
             !(candidate.mode==='clustered'&&candidate.membership.quorate&&candidate.membership.nodes[m.node]===true))fail('anchor-membership-unverified',409);
        }else{
          const anchor=await anchorEvidence(m.node);
          if(!sameRoster(anchor,candidate)||anchor.catalog_fingerprint!==candidate.catalog_fingerprint||
             anchor.attachment_catalog.fingerprint!==candidate.attachment_catalog.fingerprint)fail('node-cluster-evidence-mismatch',409);
        }
        replace(rows,addresses,next,null,nextHistory);challenges.delete(m.node);return {ok:true,node:m.node,rotated:true};
      }finally{busy=false;}
    },
    async redeem(header,m){
      if(typeof header!=='string'||!/^Bearer [0-9a-f]{64}$/.test(header))fail('invalid-invitation',401);
      sweep();const key=digest(header.slice(7)),t=tickets.get(key);
      if(!t)fail('invalid-invitation',401);
      if(pending)fail('rotation-pending',409);
      if(retired.length>=MAX_RETIRED-24)fail('retired-history-full',409);
      if(busy)fail('enrollment-busy',429);
      if(!exact(m,'certificate,host,node,port,token')||m.node!==t.node||m.host!==t.host||m.port!==9080)fail('invitation-target-mismatch',403);
      busy=true;tickets.delete(key); // consumed once, also on failure; issue a fresh invite to retry
      try{
        const id=identity(m);
        const row={node:t.node,host:t.host,port:9080,certificate:id.ca,token:id.token};
        const next=[...rows,row];build(next); // validate uniqueness and limit before any outbound request
        const anchor=await anchorEvidence(t.node);
        let candidate;
        try{candidate=await requestNode({node:t.node,host:t.host,port:9080},'base',id,{timeoutMs:12000});}
        catch{fail('node-identity-unverified',409);}
        if(!sameRoster(anchor,candidate)||anchor.catalog_fingerprint!==candidate.catalog_fingerprint||
           anchor.attachment_catalog.fingerprint!==candidate.attachment_catalog.fingerprint)fail('node-cluster-evidence-mismatch',409);
        replace(next);return {ok:true,node:t.node,enrolled:true};
      }finally{busy=false;}
    }
  };
}
