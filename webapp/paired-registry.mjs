// Optional enrollment registry layered over immutable, root-paired anchor trust.
// Only an authenticated browser operator can invite; only bearer invites can redeem.
import {readFileSync,writeFileSync,renameSync,unlinkSync,openSync,closeSync,fstatSync,constants,lstatSync} from 'node:fs';
import {resolve} from 'node:path';
import {isIP} from 'node:net';
import {X509Certificate,randomBytes,createHash} from 'node:crypto';
import {DemandCollector,loadPairedTrust,requestPairedNode,validateConfig} from './node-client.mjs';
const NODE=/^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$/, HEX=/^[a-f0-9]{64}$/;
const obj=x=>x!==null&&typeof x==='object'&&!Array.isArray(x);
const exact=(x,keys)=>obj(x)&&Object.keys(x).sort().join(',')===keys;
const fail=(message,status=400)=>{throw Object.assign(Error(message),{status});};
const digest=x=>createHash('sha256').update(x).digest('hex');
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
function save(path,rows){
  const tmp=path+'.'+randomBytes(16).toString('hex')+'.tmp';
  try{writeFileSync(tmp,JSON.stringify({schema_version:1,nodes:rows})+'\n',{flag:'wx',mode:0o600,flush:true});renameSync(tmp,path);}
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
export function loadPairedRegistry(configDir='/etc/pveshare-web',stateDir='/var/lib/pveshare-web'){
  const setup=protectedRead(resolve(configDir,'node-enrollment.json'),0,0o022,8192);
  if(!exact(setup,'allowed_cidrs,endpoint,schema_version')||setup.schema_version!==1||typeof setup.endpoint!=='string'||
     !Array.isArray(setup.allowed_cidrs)||!setup.allowed_cidrs.length||setup.allowed_cidrs.length>8)fail('invalid-node-enrollment-setup');
  const url=new URL(setup.endpoint);
  if(url.protocol!=='https:'||url.origin!==setup.endpoint)fail('invalid-node-enrollment-endpoint');
  const ranges=setup.allowed_cidrs.map(range);
  const allowed=host=>privateIP(ipv4(host))&&ranges.some(([n,b])=>within(ipv4(host),n,b));
  const raw=protectedRead(resolve(configDir,'nodes.json'),0,0o022,65536);
  if(raw.transport!=='paired-https'||raw.enable_writes!==true||raw.registration?.enabled===true)fail('paired-write-transport-required');
  const fixed=validateConfig(raw),fixedTrust=loadPairedTrust(configDir,fixed.nodes);
  const state=lstatSync(stateDir);
  if(!state.isDirectory()||state.uid!==process.getuid()||state.mode&0o077)fail('unsafe-node-enrollment-state');
  const path=resolve(stateDir,'paired-registered-nodes.json');
  let rows=[];
  try{
    const d=protectedRead(path,process.getuid(),0o077,128*1024);
    if(!exact(d,'nodes,schema_version')||d.schema_version!==1||!Array.isArray(d.nodes)||d.nodes.length>8)fail('invalid-paired-registry');
    rows=d.nodes;
  }catch(e){if(e.code!=='ENOENT')throw e;}
  function build(candidate){
    const trust=new Map(fixedTrust),pins=new Set([...trust.values()].map(x=>x.fingerprint)),tokens=new Set([...trust.values()].map(x=>x.token));
    const endpoints=[...fixed.nodes];
    for(const row of candidate){
      if(!exact(row,'certificate,host,node,port,token')||typeof row.node!=='string'||!NODE.test(row.node)||row.port!==9080||!allowed(row.host)||trust.has(row.node))fail('invalid-paired-registry');
      const id=identity(row);
      if(pins.has(id.fingerprint)||tokens.has(id.token))fail('duplicate-node-trust');
      trust.set(row.node,id);pins.add(id.fingerprint);tokens.add(id.token);
      endpoints.push({node:row.node,host:row.host,port:row.port});
    }
    const config=validateConfig({anchor:fixed.anchor,nodes:endpoints});
    return {config,trust,collector:new DemandCollector(config,(e,k)=>requestPairedNode(e,k,trust.get(e.node)))};
  }
  let current=build(rows),busy=false,writeEvidence=new Map();
  const tickets=new Map(), ttl=10*60*1000;
  function sweep(){const now=Date.now();for(const [key,t] of tickets)if(t.until<=now)tickets.delete(key);}
  function revokeTickets(node){for(const [key,t] of tickets)if(t.node===node)tickets.delete(key);}
  function replace(next){const candidate=build(next);save(path,next);rows=next;current=candidate;writeEvidence=new Map();}
  async function anchorEvidence(node){
    let a;
    try{a=await requestPairedNode(fixed.nodes.find(n=>n.node===fixed.anchor),'base',fixedTrust.get(fixed.anchor),{timeoutMs:12000});}
    catch{fail('anchor-unavailable',503);}
    if(a.mode!=='clustered'||!a.membership.quorate||!Object.hasOwn(a.membership.nodes,node)||a.membership.nodes[node]!==true)fail('node-not-in-current-quorate-roster',409);
    return a;
  }
  return {
    getConfig:()=>({anchor:current.config.anchor,nodes:current.config.nodes.filter(n=>fixedTrust.has(n.node)||(writeEvidence.get(n.node)??0)>Date.now())}),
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
        return d;
      }catch(e){if(snapshot===current)writeEvidence=new Map();throw e;}
    },
    status(node){
      sweep();
      return {state:fixedTrust.has(node)?'paired':current.trust.has(node)?'enrolled':[...tickets.values()].some(t=>t.node===node)?'pending':'not-enrolled',
        managed:rows.some(r=>r.node===node)};
    },
    async admin(m){
      if(!obj(m)||typeof m.node!=='string'||!NODE.test(m.node)||!['invite','cancel','revoke'].includes(m.action)||
        !exact(m,m.action==='invite'?'action,host,node':'action,node'))fail('invalid-node-enrollment-action');
      if(busy)fail('enrollment-busy',429);
      busy=true;
      try{
        sweep();
        if(m.action==='cancel'){revokeTickets(m.node);return {ok:true};}
        if(m.action==='revoke'){
          if(!rows.some(r=>r.node===m.node))fail('not-managed-enrollment',409);
          replace(rows.filter(r=>r.node!==m.node));revokeTickets(m.node);return {ok:true};
        }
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
    async redeem(header,m){
      if(typeof header!=='string'||!/^Bearer [0-9a-f]{64}$/.test(header))fail('invalid-invitation',401);
      sweep();const key=digest(header.slice(7)),t=tickets.get(key);
      if(!t)fail('invalid-invitation',401);
      if(busy)fail('enrollment-busy',429);
      if(!exact(m,'certificate,host,node,port,token')||m.node!==t.node||m.host!==t.host||m.port!==9080)fail('invitation-target-mismatch',403);
      busy=true;tickets.delete(key); // consumed once, also on failure; issue a fresh invite to retry
      try{
        const id=identity(m);
        const row={node:t.node,host:t.host,port:9080,certificate:id.ca,token:id.token};
        const next=[...rows,row];build(next); // validate uniqueness and limit before any outbound request
        const anchor=await anchorEvidence(t.node);
        let candidate;
        try{candidate=await requestPairedNode({node:t.node,host:t.host,port:9080},'base',id,{timeoutMs:12000});}
        catch{fail('node-identity-unverified',409);}
        if(!sameRoster(anchor,candidate)||anchor.catalog_fingerprint!==candidate.catalog_fingerprint||
           anchor.attachment_catalog.fingerprint!==candidate.attachment_catalog.fingerprint)fail('node-cluster-evidence-mismatch',409);
        replace(next);return {ok:true,node:t.node,enrolled:true};
      }finally{busy=false;}
    }
  };
}
