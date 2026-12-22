// Opt-in enrollment on the private WebApp listener. No proxy header trust.
import {readFileSync,writeFileSync,renameSync,unlinkSync} from 'node:fs';
import {isIP} from 'node:net';
import {resolve} from 'node:path';
import {randomUUID} from 'node:crypto';
import {DemandCollector,requestNodeHttp,validateConfig,validateResponse} from './node-client.mjs';

const NODE=/^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$/;
const PORT=9080, LIMIT=8;
const error=(code,status=400)=>Object.assign(Error(code),{code,status});
const ipv4=s=>typeof s==='string'&&isIP(s)===4?s.split('.').reduce((a,b)=>(a*256+Number(b))>>>0,0):null;
const within=(ip,net,bits)=>Math.floor(ip/2**(32-bits))===Math.floor(net/2**(32-bits));
const privateIP=ip=>ip!==null&&[[0x0a000000,8],[0xac100000,12],[0xc0a80000,16]].some(([n,b])=>within(ip,n,b));
function cidr(s){
  if(typeof s!=='string'||!/^\d+\.\d+\.\d+\.\d+\/(?:1[6-9]|2\d|3[0-2])$/.test(s))throw error('invalid-enrollment-network');
  const [a,b]=s.split('/'),ip=ipv4(a),bits=Number(b);
  if(!privateIP(ip)||ip%2**(32-bits)!==0)throw error('invalid-enrollment-network');
  return [ip,bits];
}
const allowed=(host,ranges)=>privateIP(ipv4(host))&&ranges.some(([n,b])=>within(ipv4(host),n,b));
const same=(a,b)=>a.node===b.node&&a.host===b.host&&a.port===b.port;
function save(path,rows){
  const tmp=path+'.'+randomUUID()+'.tmp';
  try{
    writeFileSync(tmp,JSON.stringify({schema_version:1,nodes:rows})+'\n',{flag:'wx',mode:0o600,flush:true});
    renameSync(tmp,path);
  }finally{try{unlinkSync(tmp);}catch(e){if(e.code!=='ENOENT')throw e;}}
}

export function createRegistry(config,path,{request=requestNodeHttp}={}){
  if(config.registration?.enabled!==true)return null;
  const rule=config.registration;
  if(config.transport!=='http'||!Array.isArray(rule.allowed_cidrs)||!rule.allowed_cidrs.length||rule.allowed_cidrs.length>8||
      !Array.isArray(config.nodes)||config.nodes.length>LIMIT)throw error('invalid-enrollment-config');
  const ranges=rule.allowed_cidrs.map(cidr);
  const fixed=config.nodes.length?validateConfig(config).nodes:[];
  if(fixed.some(e=>!privateIP(ipv4(e.host)))||(!fixed.length&&config.anchor!=null))
    throw error('invalid-enrollment-config');
  let rows=[];
  try{
    const raw=readFileSync(path,'utf8');
    if(raw.length>8192)throw error('invalid-enrollment-state');
    const data=JSON.parse(raw);
    if(data.schema_version!==1||!Array.isArray(data.nodes))throw error('invalid-enrollment-state');
    rows=data.nodes;
  }catch(e){if(e.code!=='ENOENT')throw e;}
  function combined(candidate){
    for(const n of candidate){
      if(!n||!NODE.test(n.node??'')||n.port!==PORT||!allowed(n.host,ranges)||
         Object.keys(n).sort().join(',')!=='host,node,port')throw error('invalid-enrollment-state');
    }
    const nodes=[...fixed,...candidate];
    if(!nodes.length)return null;
    return validateConfig({nodes,anchor:config.anchor??nodes[0].node});
  }
  let current=combined(rows),collector=current?new DemandCollector(current,request):null, busy=false;
  return {
    getConfig:()=>current,
    isConfigured:()=>current!==null,
    collect(kind){if(!collector)throw error('node-source-not-configured',503);return collector.collect(kind);},
    async register(peer,message){
      const host=peer?.startsWith('::ffff:')?peer.slice(7):peer;
      if(!allowed(host,ranges))throw error('registration-peer-denied',403);
      if(!message||typeof message!=='object'||Array.isArray(message)||
         Object.keys(message).sort().join(',')!=='node,schema_version'||
         message.schema_version!==1||typeof message.node!=='string'||!NODE.test(message.node))
        throw error('invalid-registration');
      if(busy)throw error('registration-busy',429);
      busy=true;
      try{
        const endpoint={node:message.node,host,port:PORT};
        const existing=current?.nodes.find(n=>n.node===endpoint.node||n.host===host);
        if(existing&&!same(existing,endpoint))throw error('registration-conflict',409);
        if(!existing&&(current?.nodes.length??0)>=LIMIT)throw error('registration-limit',409);
        try{validateResponse(await request(endpoint,'health',{timeoutMs:3000}),endpoint.node,'health');}
        catch{throw error('node-health-unverified',409);}
        if(existing)return {ok:true,node:endpoint.node,registered:true,changed:false};
        const next=[...rows,endpoint],candidate=combined(next);
        save(path,next);
        rows=next;current=candidate;collector=new DemandCollector(current,request);
        return {ok:true,node:endpoint.node,registered:true,changed:true};
      }finally{busy=false;}
    }
  };
}
export function loadRegistry(configDir='/etc/pveshare-web',stateDir='/var/lib/pveshare-web'){
  let config;
  try{config=JSON.parse(readFileSync(resolve(configDir,'nodes.json'),'utf8'));}
  catch(e){if(e.code==='ENOENT')return null;throw e;}
  return createRegistry(config,resolve(stateDir,'registered-nodes.json'));
}
