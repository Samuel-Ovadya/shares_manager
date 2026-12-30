// Minimal WebApp with opt-in writes. Browser access is controlled by the reverse proxy.
// No persistent SMB secrets, private node evidence, or dynamic destination from the browser.
import http from 'node:http';
import {readFileSync} from 'node:fs';
import {isIP} from 'node:net';
import {fileURLToPath} from 'node:url';
import {resolve} from 'node:path';
import {DemandCollector,requestNode,requestNodeHttp,requestPairedNode,loadPairedTrust,validateConfig} from './node-client.mjs';
import {loadWriter} from './write-client.mjs';
import {loadRegistry} from './node-registry.mjs';
import {loadGuestAgents,createAgentServer,boundedBody} from './guest-agents.mjs';

const obj=x=>x!==null&&typeof x==='object'&&!Array.isArray(x);
const str=(x,max=4096)=>typeof x==='string'&&x.length<=max?x:null;
const bool=x=>typeof x==='boolean'?x:null;
const num=x=>Number.isFinite(x)?x:null;
const findings=x=>Array.isArray(x)?x.slice(0,128).filter(v=>typeof v==='string'&&v.length<=128):[];
const assets=new Map([
  ['/',['index.html','text/html; charset=utf-8']],
  ['/app.js',['app.js','text/javascript; charset=utf-8']],
  ['/style.css',['style.css','text/css; charset=utf-8']]
]);
function attachmentRows(e){
  const actual=new Map((e.attachments??[]).map(r=>[r.id,r]));
  const desired=new Map((e.attachment_catalog?.definitions??[]).map(r=>[r.id,r]));
  return [...new Set([...actual.keys(),...desired.keys()])].map(id=>{
    const r=actual.get(id), a=r?.observed, view=desired.get(id), def=view?.desired;
    return {id:str(id,128),share_id:str(def?.share_id??a?.share_id,128),type:str(def?.type??a?.type,8),
      vmid:str(def?.vmid??a?.vmid,16)??num(a?.vmid),owner_node:str(view?view.owner_node:a?.owner_node,63),
      ownership:str(view?(view.owner_node===e.node?'local':view.owner_node?'remote':'unknown'):a?.ownership,64),
      guest_path:str(def?.guest_path??a?.guest_path), configured:bool(a?.configured),pending:bool(a?.pending),mapping_matches:bool(a?.mapping_matches),dirid:str(a?.dirid,128),runtime:str(a?.runtime,64),
      service_enabled:bool(a?.service_enabled), desired_revision:num(def?.revision),
      allowed_nodes:Array.isArray(def?.allowed_nodes)?def.allowed_nodes.filter(n=>str(n,63)!==null):null,
      desired_attached:bool(def?.desired_attached),startup_enabled:bool(def?.startup_enabled),
      registration:str(view?.registration,64),share_assignment:str(view?.share_assignment,64),
      findings:findings([...(r?.findings??[]),...(view?.findings??[])])};
  });
}
function projection(d) {
  return {kind:d.kind,generated_at:str(d.generated_at),mode:str(d.mode),roster_verified:bool(d.roster_verified),
    expected_node_count:num(d.expected_node_count),current_node_count:num(d.current_node_count),
    nodes:d.nodes.map(n=>{
      const e=n.evidence;
      return {node:str(n.node,63),member_online:bool(n.member_online),current:n.current===true,
        age_seconds:num(n.age_seconds),error:str(n.error,64),received_at:str(n.received_at),
        roster_matches:bool(n.roster_matches),catalog_matches:bool(n.catalog_matches),
        observed_at:str(e?.observed_at),warning_count:num(e?.warning_count),
        complete_for_absence:bool(e?.inventory_complete_for_absence),shares:e?e.shares.map(r=>({
          id:str(r.id,128),name:str(r.observed?.name??r.desired?.name,128),server:str(r.desired?.server??r.observed?.dsm_ip,253),mount_point:str(r.observed?.mount_point??r.desired?.mount_point),
          mount_state:str(r.observed?.mount_state,64),service_enabled:bool(r.observed?.service_enabled),
          nas_reachable:bool(r.observed?.nas_reachable),assignment:str(r.assignment,64),mount_policy:str(r.mount_policy,64),
          registration:str(r.registration,64),desired_revision:num(r.desired_revision),credential_readiness:str(r.credential_readiness,64),identity_matches:bool(r.identity_matches),findings:findings(r.findings)
        })):null,attachments:e?attachmentRows(e):null};
    })};
}
export function loadCollector(configDir='/etc/pveshare-web') {
  let raw;
  try{raw=readFileSync(resolve(configDir,'nodes.json'),'utf8');}
  catch(e){if(e.code==='ENOENT')return null;throw e;}
  const parsed=JSON.parse(raw);
  const config=validateConfig(parsed);
  if(parsed.transport==='http') {
    if(config.nodes.some(e=>isIP(e.host)!==4))throw Error('http-requires-ipv4');
    return new DemandCollector(config,(e,k)=>requestNodeHttp(e,k));
  }
  if(parsed.transport==='paired-https') {
    if(parsed.registration?.enabled===true)throw Error('paired-registry-not-supported-yet');
    const trust=loadPairedTrust(configDir,config.nodes);
    return new DemandCollector(config,(e,k)=>requestPairedNode(e,k,trust.get(e.node)));
  }
  if(parsed.transport!==undefined&&parsed.transport!=='https')throw Error('invalid-transport');
  const tls={ca:readFileSync(resolve(configDir,'tls/server-ca.crt')),
    cert:readFileSync(resolve(configDir,'tls/backend.crt')),key:readFileSync(resolve(configDir,'tls/backend.key'))};
  return new DemandCollector(config,(e,k)=>requestNode(e,k,tls));
}
export function createApp({collector=null,writer=null,registry=null,agents=null,publicDir=fileURLToPath(new URL('./public/',import.meta.url))}={}) {
  const staticFiles=new Map([...assets].map(([url,[name,type]])=>[url,{bytes:readFileSync(resolve(publicDir,name)),type}]));
  let active=0,writing=false;
  const configured=()=>collector!==null&&(collector.isConfigured?.()??true);
  const server=http.createServer({maxHeaderSize:8192,requestTimeout:10000,headersTimeout:5000},async(req,res)=>{
    const headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','Referrer-Policy':'no-referrer',
      'Content-Security-Policy':"default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
      'X-Frame-Options':'DENY'};
    const send=(code,body,type='application/json; charset=utf-8')=>{
      if(res.destroyed||res.writableEnded)return;
      const bytes=Buffer.isBuffer(body)?body:Buffer.from(JSON.stringify(body));
      res.writeHead(code,{...headers,'Content-Type':type,'Content-Length':bytes.length});res.end(bytes);
    };
    if(req.url==='/api/v1/nodes/register'){
      if(!registry){send(404,{error:'registration-disabled'});return;}
      if(req.method!=='POST'){res.setHeader('Allow','POST');send(405,{error:'method-not-allowed'});return;}
      if(req.headers.origin||req.headers['sec-fetch-site']||req.headers.forwarded||req.headers['x-forwarded-for']){
        send(403,{error:'direct-node-request-required'});return;
      }
      const length=Number(req.headers['content-length']);
      if(req.headers['content-type']!=='application/json'||req.headers['transfer-encoding']||
         !Number.isInteger(length)||length<1||length>1024){send(400,{error:'invalid-request-body'});return;}
      try{
        const chunks=[];let total=0;
        for await(const chunk of req){total+=chunk.length;if(total>1024){send(413,{error:'request-too-large'});return;}chunks.push(chunk);}
        if(total!==length){send(400,{error:'invalid-request-body'});return;}
        let message;
        try{message=JSON.parse(Buffer.concat(chunks));}catch{send(400,{error:'invalid-json'});return;}
        send(200,await registry.register(req.socket.remoteAddress,message));
      }catch(e){send([400,403,409,429].includes(e.status)?e.status:503,{error:e.status?e.code:'registration-unavailable'});}
      return;
    }
    if(req.url==='/api/v1/agent/admin'){
      if(!agents||!writer){send(404,{error:'guest-agent-disabled'});return;}
      if(req.method!=='POST'||!writer.allowsOrigin(req.headers.origin)||req.headers['x-pveshare-ui']!=='1'||
         (req.headers['sec-fetch-site']&&req.headers['sec-fetch-site']!=='same-origin')){
        send(403,{error:'request-not-allowed'});return;
      }
      try{send(200,await agents.admin(await boundedBody(req,4096)));}
      catch(e){send([400,409,429,503].includes(e.status)?e.status:503,{error:e.status?e.message:'agent-unavailable'});}
      return;
    }
    if(req.url==='/api/v1/ops'){
      if(!writer){send(404,{error:'write-disabled'});return;}
      if(req.method!=='POST'){res.setHeader('Allow','POST');send(405,{error:'method-not-allowed'});return;}
      if(!writer.allowsOrigin(req.headers.origin)||req.headers['x-pveshare-ui']!=='1'||
         (req.headers['sec-fetch-site']&&req.headers['sec-fetch-site']!=='same-origin')){
        send(403,{error:'request-not-allowed'});return;
      }
      const length=Number(req.headers['content-length']);
      if(req.headers['content-type']!=='application/json'||req.headers['transfer-encoding']||
         !Number.isInteger(length)||length<1||length>32768){send(400,{error:'invalid-request-body'});return;}
      if(writing){send(429,{error:'write-busy'});return;}
      writing=true;
      try{
        let total=0;const chunks=[];
        for await(const chunk of req){total+=chunk.length;if(total>32768){send(413,{error:'request-too-large'});return;}chunks.push(chunk);}
        if(total!==length){send(400,{error:'invalid-request-body'});return;}
        let message;
        try{message=JSON.parse(Buffer.concat(chunks));}catch{send(400,{error:'invalid-json'});return;}
        const r=await writer.request(message);
        send([200,400,403,404,409,413,415,429,503,504].includes(r.status)?r.status:503,r.data);
      }catch(e){send(['invalid-command','invalid-target-node','request-too-large'].includes(e.code)?400:503,
        {error:['invalid-command','invalid-target-node','request-too-large'].includes(e.code)?e.code:'write-unavailable-or-uncertain'});}
      finally{writing=false;}
      return;
    }
    if(req.method!=='GET'||req.headers['transfer-encoding']||Number(req.headers['content-length']||0)!==0){
      res.setHeader('Allow','GET');send(405,{error:'method-not-allowed'});return;
    }
    const url=req.url;
    if(staticFiles.has(url)){const f=staticFiles.get(url);send(200,f.bytes,f.type);return;}
    if(url==='/api/v1/health'){send(200,{ok:true,configured:configured(),read_only:writer===null,...(agents?{guest_agent_enabled:true}:{}),...(writer?{write_enabled:true,...(writer.clusterCatalog?{cluster_catalog_enabled:true}:{ }),...(writer.clusterEffects?{cluster_effects_enabled:true}:{})}:{})});return;}
    if(url!=='/api/v1/dashboard'&&url!=='/api/v1/dashboard?extended=true'){
      send(404,{error:'not-found'});return;
    }
    // Reject cross-origin browser triggers; this is not authentication.
    if(req.headers['x-pveshare-ui']!=='1'||(req.headers['sec-fetch-site']&&!['same-origin','none'].includes(req.headers['sec-fetch-site']))){
      send(403,{error:'request-not-allowed'});return;
    }
    if(!configured()){send(503,{error:'node-source-not-configured'});return;}
    if(active>=8){send(429,{error:'busy'});return;}
    active++;
    try{
      const result=await collector.collect(url.endsWith('?extended=true')?'extended':'base');
      send(200,projection(result));
    }catch(e){send(e.code==='busy'?429:503,{error:e.code==='busy'?'busy':'observation-unavailable'});}
    finally{active--;}
  });
  server.keepAliveTimeout=5000;
  server.maxConnections=64;
  return server;
}
if(process.argv[1]&&resolve(process.argv[1])===fileURLToPath(import.meta.url)){
  try{
    if(process.getuid()===0)throw Error('refusing-root');
    const host=process.env.PVESHARE_WEB_BIND||'127.0.0.1';
    const port=Number(process.env.PVESHARE_WEB_PORT||8080);
    if(!isIP(host)||!Number.isInteger(port)||port<1024||port>65535)throw Error('invalid-listen-config');
    const registry=loadRegistry();
    const collector=registry??loadCollector();
    const writer=loadWriter(undefined,registry?.getConfig);
    const agents=loadGuestAgents(writer);
    const server=createApp({collector,registry,writer,agents});
    if(agents){
      const agentServer=createAgentServer(agents);
      agentServer.on('error',()=>{console.error('Guest agent listener failed');server.close();process.exitCode=1;});
      agentServer.listen(8081,host,()=>console.log('Guest agent API ready on separate listener'));
    }
    server.on('error',()=>{console.error('WebApp listener failed');process.exitCode=1;});
    server.listen(port,host,()=>console.log('PVE Share Manager ready; node source '+(collector?'configured':'not configured')));
  }catch(e){console.error('WebApp startup failed: check runtime and source configuration');process.exitCode=1;}
}
