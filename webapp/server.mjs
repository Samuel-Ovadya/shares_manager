// Minimal WebApp with opt-in writes. Browser access is controlled by the reverse proxy.
// No persistent SMB secrets, private node evidence, or dynamic destination from the browser.
import http from 'node:http';
import {readFileSync,lstatSync,openSync,fstatSync,closeSync,constants,writeFileSync,renameSync,unlinkSync} from 'node:fs';
import {randomBytes,pbkdf2,timingSafeEqual,createHash} from 'node:crypto';
import {promisify} from 'node:util';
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
function projection(d,enrollment=null) {
  return {kind:d.kind,generated_at:str(d.generated_at),mode:str(d.mode),roster_verified:bool(d.roster_verified),
    expected_node_count:num(d.expected_node_count),current_node_count:num(d.current_node_count),
    nodes:d.nodes.map(n=>{
      const e=n.evidence;
      return {node:str(n.node,63),member_online:bool(n.member_online),current:n.current===true,
        ...(enrollment?{enrollment:enrollment.status(n.node)}:{}),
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

// Optional single-password operator authentication. Root enables the gate;
// only the password verifier is persisted, never passwords or sessions.
const derive=promisify(pbkdf2), COOKIE='pveshare_admin';
const hex64=/^[0-9a-f]{64}$/, hex32=/^[0-9a-f]{32}$/;
const authFail=(message,status=400)=>Object.assign(Error(message),{status});
const digest=value=>createHash('sha256').update(value).digest('hex');
const validPassword=p=>typeof p==='string'&&Buffer.byteLength(p,'utf8')>=12&&Buffer.byteLength(p,'utf8')<=256&&!p.includes('\0');
const kdf=(password,salt)=>derive(password,Buffer.from(salt,'hex'),600000,32,'sha256');
function readProtected(path,uid,mask,max){
  const fd=openSync(path,constants.O_RDONLY|constants.O_NOFOLLOW|constants.O_NONBLOCK);
  try{
    const st=fstatSync(fd);
    if(!st.isFile()||st.uid!==uid||(st.mode&mask)||st.size>max)throw Error('unsafe-admin-auth-file');
    return readFileSync(fd,'utf8');
  }finally{closeSync(fd);}
}
function loadVerifier(path){
  const d=JSON.parse(readProtected(path,process.getuid(),0o077,1024));
  if(!obj(d)||Object.keys(d).sort().join(',')!=='hash,salt,schema_version'||d.schema_version!==2||
     typeof d.salt!=='string'||!hex32.test(d.salt)||typeof d.hash!=='string'||!hex64.test(d.hash))throw Error('invalid-admin-verifier');
  return d;
}
function saveVerifier(path,d){
  const tmp=path+'.'+randomBytes(16).toString('hex')+'.tmp';
  try{writeFileSync(tmp,JSON.stringify(d)+'\n',{flag:'wx',mode:0o600,flush:true});renameSync(tmp,path);}
  finally{try{unlinkSync(tmp);}catch(e){if(e.code!=='ENOENT')throw e;}}
}
export function loadAdminAuth(configDir='/etc/pveshare-web',stateDir='/var/lib/pveshare-web'){
  const marker=resolve(configDir,'admin-auth.enabled');
  try{lstatSync(marker);}catch(e){if(e.code!=='ENOENT')throw e;
    try{lstatSync(resolve(stateDir,'admin-password.json'));}catch(missing){if(missing.code==='ENOENT')return null;throw missing;}
    throw Error('admin-auth-marker-missing');
  }
  if(readProtected(marker,0,0o022,32)!=='1\n')throw Error('invalid-admin-auth-marker');
  const state=lstatSync(stateDir);
  if(!state.isDirectory()||state.uid!==process.getuid()||(state.mode&0o077))throw Error('unsafe-admin-auth-state-dir');
  const path=resolve(stateDir,'admin-password.json');
  let verifier=loadVerifier(path);
  const cfg=JSON.parse(readProtected(resolve(configDir,'nodes.json'),0,0o022,65536));
  const origins=Object.hasOwn(cfg,'write_origins')?cfg.write_origins:[cfg.write_origin];
  if(!Array.isArray(origins)||origins.length<1||origins.length>8||origins.some(s=>{
    if(typeof s!=='string')return true;
    const u=new URL(s);return !['http:','https:'].includes(u.protocol)||u.origin!==s;
  }))throw Error('invalid-admin-auth-origins');
  const allowed=new Set(origins), sessions=new Map();
  let busy=false;
  const attempts=new Map(), failureLifetime=5*60*1000, maxPeers=128;
  function throttle(key,now){
    for(const [k,v] of attempts)if(now-v.last>=failureLifetime)attempts.delete(k);
    return attempts.get(key);
  }
  function failed(key,now){
    let v=attempts.get(key)??{count:0,until:0,last:now};
    if(v.until&&now>=v.until)v={count:0,until:0,last:now};
    v.count++;v.last=now;
    if(v.count>=5){v.until=now+60000;v.count=0;}
    attempts.delete(key);
    if(attempts.size>=maxPeers)attempts.delete(attempts.keys().next().value);
    attempts.set(key,v);
  }
  const idle=30*60*1000, lifespan=12*60*60*1000;
  function sweep(now){for(const [key,s] of sessions)if(now>=s.expires||now-s.seen>=idle)sessions.delete(key);}
  function session(req,touch=true){
    const now=Date.now();sweep(now);
    const values=(req.headers.cookie??'').split(';').map(v=>v.trim()).filter(v=>v.startsWith(COOKIE+'='));
    if(values.length!==1)return null;
    const token=values[0].slice(COOKIE.length+1);
    if(!hex64.test(token))return null;
    const key=digest(token),s=sessions.get(key);
    if(!s)return null;
    if(touch)s.seen=now;
    return {key,...s};
  }
  function cookie(res,token,secure){
    res.setHeader('Set-Cookie',COOKIE+'='+token+'; Path=/; HttpOnly; SameSite=Strict'+(secure?'; Secure':'')+(token?'; Max-Age=43200':'; Max-Age=0'));
  }
  function confirmOrigin(req){
    const origin=req.headers.origin;
    if(!allowed.has(origin)||req.headers['x-pveshare-ui']!=='1'||
       (req.headers['sec-fetch-site']&&req.headers['sec-fetch-site']!=='same-origin'))throw authFail('request-not-allowed',403);
    return origin.startsWith('https:');
  }
  return {
    authorized:req=>!!session(req),
    status:req=>({enabled:true,authenticated:!!session(req)}),
    async action(req,res,action){
      const secure=confirmOrigin(req);
      if(action==='logout'){
        const body=await boundedBody(req,128);if(!obj(body)||Object.keys(body).length)throw authFail('invalid-request');
        const s=session(req,false);if(s)sessions.delete(s.key);
        cookie(res,'',secure);return {ok:true};
      }
      const d=await boundedBody(req,2048);
      if(!obj(d))throw authFail('invalid-request');
      const changing=action==='change'?session(req,false):null;
      if(action==='change'&&!changing)throw authFail('authentication-required',401);
      if(Object.keys(d).sort().join(',')!==(action==='login'?'password':'current_password,new_password'))throw authFail('invalid-request');
      if(action==='change'&&!validPassword(d.new_password))throw authFail('new-password-must-be-12-to-256-bytes');
      // Use the actual transport peer, never untrusted forwarded headers.
      const key=changing?'change:'+changing.key:'login:'+(req.socket.remoteAddress??'unknown');
      const now=Date.now();
      if(busy||now<(throttle(key,now)?.until??0))throw authFail('authentication-busy-retry-later',429);
      // Acquire the global KDF slot before yielding; one password derivation at a time bounds CPU use.
      busy=true;
      try{
        const p=action==='login'?d.password:d.current_password;
        if(!validPassword(p)){failed(key,Date.now());throw authFail('invalid-password',401);}
        const actual=await kdf(p,verifier.salt);
        if(!timingSafeEqual(actual,Buffer.from(verifier.hash,'hex'))){
          failed(key,Date.now());
          throw authFail('invalid-password',401);
        }
        attempts.delete(key);
        if(action==='change'){
          if(!session(req,false))throw authFail('authentication-required',401);
          const salt=randomBytes(16).toString('hex'), hash=(await kdf(d.new_password,salt)).toString('hex');
          const next={schema_version:2,salt,hash};
          saveVerifier(path,next);verifier=next;sessions.clear();cookie(res,'',secure);
          return {ok:true};
        }
        const now=Date.now();sweep(now);
        const old=session(req,false);if(old)sessions.delete(old.key);
        if(sessions.size>=32)sessions.delete(sessions.keys().next().value);
        const token=randomBytes(32).toString('hex');
        sessions.set(digest(token),{seen:now,expires:now+lifespan});
        cookie(res,token,secure);return {ok:true};
      }finally{busy=false;}
    }
  };
}

export function createApp({collector=null,writer=null,registry=null,agents=null,adminAuth=null,enrollment=null,publicDir=fileURLToPath(new URL('./public/',import.meta.url))}={}) {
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
    // Machine enrollment retains its separate protocol; never treats a browser session as a machine credential.
    if(req.url==='/api/v1/auth/status'){
      if(req.method!=='GET'){send(405,{error:'method-not-allowed'});return;}
      send(200,adminAuth?adminAuth.status(req):{enabled:false,authenticated:true});return;
    }
    const authAction=req.url==='/api/v1/auth/login'?'login':req.url==='/api/v1/auth/logout'?'logout':req.url==='/api/v1/auth/change'?'change':null;
    if(authAction){
      if(!adminAuth){send(404,{error:'admin-auth-disabled'});return;}
      if(req.method!=='POST'){send(405,{error:'method-not-allowed'});return;}
      try{send(200,await adminAuth.action(req,res,authAction));}
      catch(e){send([400,401,403,413,429].includes(e.status)?e.status:503,{error:e.status?e.message:'authentication-unavailable'});}
      return;
    }
    // Static shell and operational readiness remain available; inventory and all
    // browser API operations fail closed when the password gate is enabled.
    if(adminAuth&&!staticFiles.has(req.url)&&req.url!=='/api/v1/health'&&req.url!=='/api/v1/nodes/register'&&!adminAuth.authorized(req)){
      send(401,{error:'authentication-required'});return;
    }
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
    if(req.url==='/api/v1/nodes/enrollment/admin'){
      if(!enrollment||!adminAuth||!writer){send(404,{error:'node-enrollment-disabled'});return;}
      if(req.method!=='POST'||!writer.allowsOrigin(req.headers.origin)||!req.headers.origin?.startsWith('https://')||
         req.headers['x-pveshare-ui']!=='1'||(req.headers['sec-fetch-site']&&req.headers['sec-fetch-site']!=='same-origin')){
        send(403,{error:'https-admin-origin-required'});return;
      }
      try{send(200,await enrollment.admin(await boundedBody(req,4096)));}
      catch(e){send([400,401,403,409,429,503].includes(e.status)?e.status:503,{error:e.status?e.message:'node-enrollment-unavailable'});}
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
    if(url==='/api/v1/health'){send(200,{ok:true,configured:configured(),read_only:writer===null,...(agents?{guest_agent_enabled:true}:{}),...(enrollment?{node_enrollment_enabled:true}:{}),...(writer?{write_enabled:true,...(writer.clusterCatalog?{cluster_catalog_enabled:true}:{ }),...(writer.clusterEffects?{cluster_effects_enabled:true}:{})}:{})});return;}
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
      send(200,projection(result,enrollment));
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
    const adminAuth=loadAdminAuth();
    // Enrollment is opt-in; a missing module or removed config with persisted
    // dynamic trust fails closed rather than reverting to the legacy registry.
    const exists=path=>{try{lstatSync(path);return true;}catch(e){if(e.code==='ENOENT')return false;throw e;}};
    let enrollment=null;
    if(exists('/etc/pveshare-web/node-enrollment.json')){
      if(!adminAuth)throw Error('node-enrollment-requires-admin-auth');
      const {loadPairedRegistry}=await import('./paired-registry.mjs');
      enrollment=loadPairedRegistry();
    }else if(exists('/var/lib/pveshare-web/paired-registered-nodes.json'))throw Error('node-enrollment-config-missing');
    const registry=enrollment?null:loadRegistry();
    const collector=enrollment??registry??loadCollector();
    const writer=loadWriter(undefined,enrollment?.getConfig??registry?.getConfig,enrollment?.getIdentity,enrollment?.getGuestTarget);
    if(writer&&!adminAuth)throw Error('write-management-requires-admin-auth');
    const agents=loadGuestAgents(writer);
    const server=createApp({collector,registry,writer,agents,adminAuth,enrollment});
    if(agents||enrollment){
      const agentServer=createAgentServer(agents,enrollment);
      agentServer.on('error',()=>{console.error('Machine listener failed');server.close();process.exitCode=1;});
      agentServer.listen(8081,host,()=>console.log('Machine API ready on separate listener'));
    }
    server.on('error',()=>{console.error('WebApp listener failed');process.exitCode=1;});
    server.listen(port,host,()=>console.log('PVE Share Manager ready; node source '+(collector?'configured':'not configured')));
  }catch(e){console.error('WebApp startup failed: check runtime and source configuration');process.exitCode=1;}
}
