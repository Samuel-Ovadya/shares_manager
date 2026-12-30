// Read-only backend transport. No network listener, timers, credentials in results,
// or endpoint selection from browser input. Native Node.js HTTPS, no dependencies.
import https from 'node:https';
import http from 'node:http';
import {isIP} from 'node:net';
import {openSync,fstatSync,readSync,closeSync,constants} from 'node:fs';
import {resolve} from 'node:path';
import {X509Certificate} from 'node:crypto';
import {checkServerIdentity} from 'node:tls';

const NODE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$/;
const HEX = /^[a-f0-9]{64}$/;
const MAX_RESPONSE = 4 * 1024 * 1024;
const MAX_NODES = 8;
const ROUTES = {health:'/api/v1/health', base:'/api/v1/status', extended:'/api/v1/status?extended=true'};
const obj = x => x !== null && typeof x === 'object' && !Array.isArray(x);
const bad = code => Object.assign(new Error(code), {code});
const requireValue = (ok, code='invalid-response') => {if (!ok) throw bad(code);};
const exact = (o,k) => Object.hasOwn(o,k);
const allowedHost = host => typeof host === 'string' && (isIP(host) || /^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?$/.test(host));

export function validateConfig(config) {
  requireValue(obj(config) && Array.isArray(config.nodes) && config.nodes.length > 0 &&
    config.nodes.length <= MAX_NODES && NODE.test(config.anchor ?? ''), 'invalid-config');
  const names = new Set(), addresses = new Set();
  const nodes = config.nodes.map(n => {
    requireValue(obj(n) && typeof n.node === 'string' && NODE.test(n.node) &&
      allowedHost(n.host) && Number.isInteger(n.port) && n.port >= 1024 && n.port <= 65535,
      'invalid-config');
    const address = JSON.stringify([n.host.toLowerCase(),n.port]);
    requireValue(!names.has(n.node) && !addresses.has(address),'invalid-config');
    names.add(n.node); addresses.add(address);
    return Object.freeze({node:n.node,host:n.host,port:n.port});
  });
  requireValue(names.has(config.anchor),'invalid-config');
  return Object.freeze({anchor:config.anchor,nodes:Object.freeze(nodes)});
}

// Only root can modify this store; it is never included in a dashboard result.
export function loadPairedTrust(configDir,nodes) {
  const fd=openSync(resolve(configDir,'node-trust.json'),constants.O_RDONLY|constants.O_NOFOLLOW|constants.O_NONBLOCK);
  let raw;
  try {
    const st=fstatSync(fd);
    requireValue(st.isFile()&&st.uid===0&&!(st.mode&0o037)&&st.nlink===1&&st.size<=128*1024,'invalid-node-trust');
    const bytes=Buffer.alloc(st.size+1);
    let size=0;
    while(size<bytes.length){
      const n=readSync(fd,bytes,size,bytes.length-size,null);
      if(!n)break;
      size+=n;
    }
    requireValue(size===st.size,'invalid-node-trust');
    raw=bytes.subarray(0,size).toString('utf8');
  } finally {closeSync(fd);}
  const d=JSON.parse(raw);
  requireValue(obj(d)&&d.schema_version===1&&obj(d.nodes)&&Object.keys(d).length===2&&
    Object.keys(d.nodes).length===nodes.length,'invalid-node-trust');
  const trust=new Map(), fingerprints=new Set(),tokens=new Set();
  for(const n of nodes){
    const row=Object.hasOwn(d.nodes,n.node)?d.nodes[n.node]:null;
    requireValue(isIP(n.host)===4&&obj(row)&&Object.keys(row).sort().join(',')==='certificate,token'&&
      typeof row.certificate==='string'&&row.certificate.length<=8192&&
      typeof row.token==='string'&&HEX.test(row.token),'invalid-node-trust');
    const cert=new X509Certificate(row.certificate);
    const fingerprint=cert.fingerprint256;
    requireValue(!fingerprints.has(fingerprint)&&!tokens.has(row.token),'duplicate-node-trust');
    fingerprints.add(fingerprint);tokens.add(row.token);
    trust.set(n.node,Object.freeze({ca:row.certificate,fingerprint,token:row.token}));
  }
  return trust;
}

export function pairedOptions(identity) {
  requireValue(identity?.ca&&identity?.fingerprint&&HEX.test(identity.token??''),'missing-node-trust');
  // Stable TLS name is independent of IP. Verify chain, hostname and leaf pin.
  return {ca:identity.ca,servername:'pveshare-node.invalid',rejectUnauthorized:true,minVersion:'TLSv1.2',
    checkServerIdentity:(name,cert)=>{
      const invalid=checkServerIdentity(name,cert);
      if(invalid)return invalid;
      if(cert.fingerprint256!==identity.fingerprint)return bad('node-certificate-mismatch');
    }};
}

export function validateResponse(data,node,kind,now=Date.now()) {
  requireValue(obj(data) && data.ok === true && data.read_only === true &&
    data.schema_version === 1 && data.node === node);
  if (kind === 'health') {
    requireValue(data.api_version === 1);
    return data;
  }
  requireValue(['standalone','clustered','clustered-or-ambiguous'].includes(data.mode) &&
    typeof data.observed_at === 'string' &&
    /T.*(?:Z|[+-]\d\d:\d\d)$/.test(data.observed_at));
  const age = now - Date.parse(data.observed_at);
  requireValue(Number.isFinite(age) && age >= -5000 && age <= 90000,'stale-observation');
  requireValue(typeof data.catalog_fingerprint === 'string' && HEX.test(data.catalog_fingerprint) &&
    obj(data.attachment_catalog) && typeof data.attachment_catalog.fingerprint === 'string' &&
    HEX.test(data.attachment_catalog.fingerprint));
  requireValue(obj(data.probes) && data.probes.vm_requested === false &&
    data.probes.connectivity_requested === (kind === 'extended'));
  requireValue(Number.isSafeInteger(data.warning_count) && data.warning_count >= 0 &&
    typeof data.inventory_complete_for_absence === 'boolean' &&
    !(data.warning_count && data.inventory_complete_for_absence));
  const membership = data.membership;
  if (data.mode === 'clustered') {
    requireValue(obj(membership) && typeof membership.quorate === 'boolean' &&
      obj(membership.nodes) && Object.keys(membership.nodes).length <= MAX_NODES &&
      exact(membership.nodes,node) && Object.entries(membership.nodes).every(([n,v])=>NODE.test(n)&&typeof v==='boolean') &&
      (!membership.quorate || membership.nodes[node] === true));
  } else requireValue(membership === null);
  for(const key of ['shares','attachments']) {
    const rows=data[key];
    requireValue(Array.isArray(rows) && rows.length<=4096);
    const seen=new Set();
    for(const row of rows) {
      requireValue(obj(row) && typeof row.id==='string' && /^[A-Za-z0-9._-]{1,128}$/.test(row.id) &&
        !seen.has(row.id) && exact(row,'observed'));
      seen.add(row.id);
      if(row.observed===null && key==='shares') continue;
      const actual=row.observed;
      requireValue(obj(actual) && actual.id===row.id);
      if(key==='shares') {
        requireValue(['matching','absent','conflict','unknown'].includes(actual.mount_state) &&
          actual.mounted === (actual.mount_state==='unknown'?null:actual.mount_state==='matching'));
      } else {
        const owner=actual.owner_node;
        const relation=owner===null?'unknown':owner===node?'local':'remote';
        requireValue((owner===null||(typeof owner==='string'&&NODE.test(owner))) &&
          actual.ownership===relation && ['matching','absent','conflict','unknown'].includes(actual.runtime));
        if(relation!=='local') requireValue(actual.runtime==='unknown' &&
          ['configured','mapping_matches','slot_conflict','attached','observed_guest_paths','service_enabled','unit_file_state','service_active'].every(k=>actual[k]===null));
      }
    }
  }
  return data;
}

function transportRequest(endpoint, kind, tls, transport, {timeoutMs=85000,maxResponse=MAX_RESPONSE}={}) {
  requireValue(Object.hasOwn(ROUTES,kind),'invalid-route');
  const paired=transport==='paired-https';
  const secure=transport==='https'||paired;
  if(secure&&!paired) requireValue(tls?.ca && tls?.cert && tls?.key,'missing-tls');
  const security=paired?pairedOptions(tls):secure?{ca:tls.ca,cert:tls.cert,key:tls.key,rejectUnauthorized:true,minVersion:'TLSv1.2'}:{};
  return new Promise((resolve,reject)=>{
    let done=false, timer;
    const finish=(error,value)=>{if(done)return;done=true;clearTimeout(timer);error?reject(error):resolve(value);};
    const req=(secure?https:http).request({
      hostname:endpoint.host, port:endpoint.port,path:ROUTES[kind],method:'GET',
      ...security,
      agent:false,headers:{Accept:'application/json',Connection:'close',...(paired?{Authorization:'Bearer '+tls.token}:{})},maxHeaderSize:8192,
    },res=>{
      if(res.statusCode!==200) {
        finish(bad(({429:'busy',503:'unavailable',504:'timeout'})[res.statusCode]??'http-rejected'));
        res.destroy();return;
      }
      if(!/^application\/json(?:\s*;|$)/i.test(res.headers['content-type']??'') ||
         (res.headers['content-encoding'] && res.headers['content-encoding']!=='identity') ||
         Number(res.headers['content-length'])>maxResponse) {
        finish(bad('invalid-response'));res.destroy();return;
      }
      let size=0;const chunks=[];
      res.on('data',chunk=>{size+=chunk.length;if(size>maxResponse){finish(bad('response-too-large'));res.destroy();}else chunks.push(chunk);});
      res.on('error',()=>finish(bad('unavailable')));
      res.on('aborted',()=>finish(bad('unavailable')));
      res.on('end',()=>{
        try {const d=JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(Buffer.concat(chunks)));
          finish(null,validateResponse(d,endpoint.node,kind));}
        catch(e){finish(bad(e.code==='stale-observation'?'stale-observation':'invalid-response'));}
      });
    });
    timer=setTimeout(()=>{finish(bad('timeout'));req.destroy();},timeoutMs);
    req.on('error',()=>finish(bad('transport-rejected')));
    req.end();
  });
}

export function requestNode(endpoint,kind,tls,options) { return transportRequest(endpoint,kind,tls,'https',options); }
export function requestPairedNode(endpoint,kind,identity,options) {return transportRequest(endpoint,kind,identity,'paired-https',options);}
export function requestNodeHttp(endpoint,kind,options) {
  requireValue(isIP(endpoint.host)===4,'http-requires-ipv4');
  return transportRequest(endpoint,kind,null,'http',options);
}

function sameRoster(a,b) {
  if (a.mode!==b.mode) return false;
  if(a.membership===null || b.membership===null) return a.membership===b.membership;
  const x=a.membership,y=b.membership;
  return x.quorate===y.quorate &&
    Object.keys(x.nodes).length===Object.keys(y.nodes).length &&
    Object.entries(x.nodes).every(([n,v])=>exact(y.nodes,n)&&y.nodes[n]===v);
}

// Results never collapse per-node evidence into inferred global absence.
// An explicit anchor supplies roster/context, not authorization. No caching or polling.
export class DemandCollector {
  #config; #request; #flight=null; #concurrency;
  constructor(config,request,{concurrency=2}={}) {
    this.#config=validateConfig(config);
    requireValue(typeof request==='function' && Number.isInteger(concurrency) && concurrency>=1 && concurrency<=4,'invalid-config');
    this.#request=request; this.#concurrency=concurrency;
  }
  collect(kind='base') {
    requireValue(kind==='base'||kind==='extended','invalid-route');
    if(this.#flight) {
      if(this.#flight.kind===kind) return this.#flight.promise;
      return Promise.reject(bad('busy'));
    }
    const promise=this.#run(kind).finally(()=>{this.#flight=null;});
    this.#flight={kind,promise}; return promise;
  }
  async #run(kind) {
    const results=new Map(), nodes=this.#config.nodes;
    let cursor=0;
    await Promise.all(Array.from({length:Math.min(this.#concurrency,nodes.length)},async()=>{
      while(cursor<nodes.length) {
        const endpoint=nodes[cursor++];
        try {
          const data=validateResponse(await this.#request(endpoint,kind),endpoint.node,kind);
          results.set(endpoint.node,{evidence:data,received_at:new Date().toISOString(),error:null});
        } catch(e) {
          const errors=['busy','unavailable','timeout','transport-rejected','http-rejected','invalid-response','response-too-large','stale-observation'];
          results.set(endpoint.node,{evidence:null,received_at:null,error:errors.includes(e.code)?e.code:'unavailable'});
        }
      }
    }));
    const anchor=results.get(this.#config.anchor)?.evidence;
    const verified=!!anchor && (anchor.mode==='standalone'||(anchor.mode==='clustered'&&anchor.membership.quorate));
    const roster=verified?(anchor.mode==='standalone'?{[anchor.node]:true}:anchor.membership.nodes):{};
    const now=Date.now();
    const names=[...new Set([...Object.keys(roster),...nodes.map(n=>n.node)])].sort();
    const rows=names.map(node=>{
      const r=results.get(node)??{evidence:null,received_at:null,error:'unconfigured'};
      const e=r.evidence, age=e?(now-Date.parse(e.observed_at))/1000:null;
      const rosterMatches=!!(verified&&e&&sameRoster(anchor,e));
      const catalogMatches=!!(anchor&&e&&anchor.catalog_fingerprint===e.catalog_fingerprint&&
        anchor.attachment_catalog.fingerprint===e.attachment_catalog.fingerprint);
      const current=!!(verified&&exact(roster,node)&&roster[node]===true&&rosterMatches&&catalogMatches&&age>=-5&&age<=90);
      return {node,member_online:exact(roster,node)?roster[node]:null, current,
        roster_matches:rosterMatches,catalog_matches:catalogMatches,age_seconds:age,...r};
    });
    return {ok:true,schema_version:1,read_only:true,kind,generated_at:new Date(now).toISOString(),
      mode:anchor?.mode??null,roster_verified:verified,expected_node_count:verified?Object.keys(roster).length:null,
      current_node_count:rows.filter(r=>r.current).length,nodes:rows};
  }
}
