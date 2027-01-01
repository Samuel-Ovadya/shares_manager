// Opt-in browser-to-node forwarding for an explicitly configured private HTTP node.
// The caller must enforce the configured browser origin; this is not user auth.
import http from 'node:http';
import https from 'node:https';
import {readFileSync} from 'node:fs';
import {resolve} from 'node:path';
import {isIP} from 'node:net';
import {validateConfig,loadPairedTrust,pairedOptions} from './node-client.mjs';

const MAX_BODY=32768,MAX_RESPONSE=4*1024*1024;
const GUEST_READ_COMMANDS=new Set(["resolve-guest","guest-agent-config","guest-agent-catalog"]);
const COMMANDS=new Set(['catalog','attachment-catalog','resolve-guest','attachment-power-state','guest-catalog','guest-agent-config','set-attachment-nodes','create-attachment','set-attachment-policy','prepare-attachment-action','create-share','edit-share','delete-share','set-share-nodes','set-share-modes','deassign-share-node','provision-credentials','credential-status','update-credentials','set-policy','assign-node','prepare-action','prepare-preview',
  'prepare-startup-apply','enqueue','get-operation','list-operations']);
function fail(code){return Object.assign(Error(code),{code});}
export function loadWriter(configDir='/etc/pveshare-web',getConfig=null,getIdentity=null,getGuestTarget=null){
  let config;
  try{config=JSON.parse(readFileSync(resolve(configDir,'nodes.json'),'utf8'));}
  catch(e){if(e.code==='ENOENT')return null;throw e;}
  if(config.enable_writes!==true)return null;
  if(!['http','paired-https'].includes(config.transport))throw fail('explicit-write-transport-required');
  const paired=config.transport==='paired-https';
  if(paired&&(config.registration?.enabled===true||Boolean(getConfig)!==Boolean(getIdentity)))throw fail('invalid-paired-registry');
  if((getGuestTarget&&!getIdentity)||(!paired&&getIdentity))throw fail('invalid-paired-registry');
  // A browser origin includes its scheme, host and non-default port.
  // Preserve the original single-origin configuration for existing deployments.
  if(Object.hasOwn(config,'write_origins')&&Object.hasOwn(config,'write_origin'))throw fail('ambiguous-write-origins');
  const origins=Object.hasOwn(config,'write_origins')?config.write_origins:[config.write_origin];
  if(!Array.isArray(origins)||origins.length<1||origins.length>8||new Set(origins).size!==origins.length)throw fail('invalid-write-origin');
  for(const value of origins){
    if(typeof value!=='string')throw fail('invalid-write-origin');
    const origin=new URL(value);
    if(!['http:','https:'].includes(origin.protocol)||origin.origin!==value)throw fail('invalid-write-origin');
  }
  const allowedOrigins=new Set(origins);
  const fixed=getConfig?[]:validateConfig(config).nodes;
  if(fixed.some(n=>isIP(n.host)!==4))throw fail('invalid-write-endpoint');
  const trust=paired&&!getIdentity?loadPairedTrust(configDir,fixed):null;
  return {anchor:config.anchor,allowsOrigin:origin=>allowedOrigins.has(origin),clusterCatalog:config.enable_cluster_catalog===true,clusterEffects:config.enable_cluster_catalog===true&&config.enable_cluster_effects===true,async guestRead(message){
    if(!paired||!message||!GUEST_READ_COMMANDS.has(message.command)||
      Object.keys(message).sort().join(',')!=='command,node,vmid')return Promise.reject(fail('invalid-guest-read'));
    const target=()=>{
      if(getGuestTarget)return getGuestTarget(message.node);
      const endpoint=(getConfig?getConfig()?.nodes??[]:fixed).find(n=>n.node===message.node);
      return endpoint?{endpoint,identity:getIdentity?getIdentity(endpoint.node):trust.get(endpoint.node)}:null;
    };
    const selected=target();
    if(!selected?.identity)throw fail('invalid-target-node');
    const response=await requestWrite(selected.endpoint,message,selected.identity,true,true);
    // Discard in-flight results if enrollment, address or pin changed.
    const latest=target();
    if(!latest||latest.endpoint!==selected.endpoint||latest.identity!==selected.identity)
      throw fail('guest-read-unavailable');
    return response;
  },request(message){
    if(!message||typeof message!=='object'||Array.isArray(message)||!COMMANDS.has(message.command))
      return Promise.reject(fail('invalid-command'));
    const endpoint=(getConfig?getConfig()?.nodes??[]:fixed).find(n=>n.node===message.node);
    if(!endpoint)return Promise.reject(fail('invalid-target-node'));
    return requestWrite(endpoint,message,paired?(getIdentity?getIdentity(endpoint.node):trust.get(endpoint.node)):null,paired).then(r=>{
      if(message.command==='credential-status'){
        const c=r.data.credential;
        if(r.status===200&&r.data.ok===true&&['missing','invalid','unverified','provisioned'].includes(c?.readiness)&&
          (c.update_token===null||typeof c.update_token==='string'&&/^[a-f0-9]{64}$/.test(c.update_token)))
          return {status:200,data:{ok:true,credential:{readiness:c.readiness,update_token:c.update_token,authentication_verified:false}}};
        return {status:r.status===200?503:r.status,data:{ok:false,error:'credential-status-unavailable'}};
      }
      if(!['provision-credentials','update-credentials'].includes(message.command))return r;
      // The response to a secret-bearing command is constrained independently
      // of the node response; never reflect arbitrary fields or error strings.
      if(r.status===200&&r.data.ok===true&&r.data.credential?.readiness==='provisioned'&&
         typeof r.data.credential.changed==='boolean'){
        return {status:200,data:{ok:true,credential:{readiness:'provisioned',
          authentication_verified:false,changed:r.data.credential.changed}}};
      }
      return {status:r.status===200?503:r.status,data:{ok:false,error:'credential-provision-rejected-or-uncertain'}};
    });
  }};
}
export function requestWrite(endpoint,message,identity=null,paired=false,guestRead=false){
  if(guestRead&&(!paired||!GUEST_READ_COMMANDS.has(message.command)))return Promise.reject(fail("invalid-guest-read"));
  const unavailable=guestRead?"guest-read-unavailable":"write-unavailable-or-uncertain";
  const options=paired?pairedOptions(identity):{};
  const body=Buffer.from(JSON.stringify(message));
  if(body.length>MAX_BODY)return Promise.reject(fail('request-too-large'));
  return new Promise((resolve,reject)=>{
    let done=false,timeout;
    const finish=(err,value)=>{if(done)return;done=true;clearTimeout(timeout);err?reject(err):resolve(value);};
    const req=(paired?https:http).request({hostname:endpoint.host,port:endpoint.port,path:guestRead?'/api/v1/guest-read':'/api/v1/write',method:'POST',agent:false,...options,
      headers:{'Content-Type':'application/json','Content-Length':body.length,Connection:'close',...(paired?{Authorization:'Bearer '+identity.token}:{})}},res=>{
      let size=0;const chunks=[];
      if(!/^application\/json(?:\s*;|$)/i.test(res.headers['content-type']??'')){finish(fail(unavailable));res.destroy();return;}
      res.on('data',chunk=>{size+=chunk.length;if(size>(guestRead?512*1024:MAX_RESPONSE)){finish(fail(unavailable));res.destroy();}else chunks.push(chunk);});
      res.on('aborted',()=>finish(fail(unavailable)));
      res.on('error',()=>finish(fail(unavailable)));
      res.on('end',()=>{try{const data=JSON.parse(Buffer.concat(chunks));if(typeof data.ok!=='boolean')throw Error();finish(null,{status:res.statusCode,data});}catch{finish(fail(unavailable));}});
    });
    timeout=setTimeout(()=>{finish(fail(unavailable));req.destroy();},guestRead?(message.command==="guest-agent-config"?14000:3500):90000);
    req.on('error',()=>finish(fail(unavailable)));req.end(body);
  });
}
