// Dedicated guest listener and operator-only enrollment/policies. No guest
// request reaches the management dispatcher; node/vmid come only from tokens.
import http from 'node:http';
import {readFileSync,writeFileSync,renameSync,unlinkSync,lstatSync} from 'node:fs';
import {resolve} from 'node:path';
import {fileURLToPath} from 'node:url';
import {createHash,randomBytes,timingSafeEqual} from 'node:crypto';
const NODE=/^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$/,VM=/^[1-9][0-9]{0,8}$/,ID=/^[a-f0-9]{32}$/,TOKEN=/^[a-f0-9]{64}$/;
const POLICIES=new Set(['manual','automatic','disabled']);
const STATES=new Set(['mounted','manual','waiting','disabled','conflict','failed','busy','unmounted']);
const obj=x=>x!==null&&typeof x==='object'&&!Array.isArray(x);
const exact=(o,keys)=>obj(o)&&Object.keys(o).sort().join(',')===[...keys].sort().join(',');
const fail=(code,status=400)=>{throw Object.assign(Error(code),{status});};
const hash=s=>createHash('sha256').update(s).digest('hex');
const str=(s,max=4096)=>typeof s==='string'&&s.length<=max&&!/[\x00-\x1f\x7f]/.test(s);
const target=(node,vmid)=>NODE.test(node??'')&&VM.test(vmid??'')&&typeof node==='string'&&typeof vmid==='string';
function policy(p){return exact(p,['policy','read_only','shortcut'])&&POLICIES.has(p.policy)&&typeof p.read_only==='boolean'&&typeof p.shortcut==='boolean';}
const manual=()=>({policy:'manual',read_only:false,shortcut:false});
function validateRows(rows){
  if(!Array.isArray(rows)||rows.length>128)fail('agent-state-invalid',503);
  const keys=new Set(),hashes=new Set();
  for(const a of rows){
    if(!exact(a,['node','vmid','token_hash','policies','instance'])||!target(a.node,a.vmid)||!TOKEN.test(a.token_hash??'')||
      !(a.instance===null||typeof a.instance==='string'&&TOKEN.test(a.instance))||keys.has(a.vmid)||hashes.has(a.token_hash)||!obj(a.policies)||Object.keys(a.policies).length>64||
      Object.entries(a.policies).some(([id,p])=>!ID.test(id)||!policy(p)))fail('agent-state-invalid',503);
    keys.add(a.vmid);hashes.add(a.token_hash);
  }
  return rows;
}
function readState(path){
  try{
    const st=lstatSync(path);
    if(!st.isFile()||st.uid!==process.getuid()||st.mode&0o077||st.size>512*1024)fail('agent-state-invalid',503);
    const d=JSON.parse(readFileSync(path,'utf8'));
    if(!exact(d,['schema_version','agents'])||![1,2].includes(d.schema_version)||!Array.isArray(d.agents)||d.agents.length>128)fail('agent-state-invalid',503);
    if(d.schema_version===1){
      if(d.agents.some(a=>!exact(a,['node','vmid','token_hash','policies'])))fail('agent-state-invalid',503);
      // Never silently grant a legacy token access to a current guest.
      return validateRows(d.agents.map(a=>({...a,instance:null})));
    }
    return validateRows(d.agents);
  }catch(e){if(e.code==='ENOENT')return [];throw e;}
}
function saveState(path,rows){
  validateRows(rows);
  const tmp=path+'.'+randomBytes(16).toString('hex')+'.tmp';
  try{writeFileSync(tmp,JSON.stringify({schema_version:2,agents:rows})+'\n',{flag:'wx',mode:0o600,flush:true});renameSync(tmp,path);}
  finally{try{unlinkSync(tmp);}catch(e){if(e.code!=='ENOENT')throw e;}}
}
function validatedConfig(d,vmid){
  if(!obj(d)||d.vmid!==vmid||typeof d.guest_instance!=='string'||!TOKEN.test(d.guest_instance)||!Array.isArray(d.attachments)||d.attachments.length>64)fail('agent-config-unavailable',503);
  const ids=new Set();
  return d.attachments.map(a=>{
    if(!exact(a,['id','name','tag','guest_path','device_state','revision'])||!ID.test(a.id??'')||ids.has(a.id)||
       !str(a.name,128)||a.tag!=='sm'+a.id.slice(0,12)||!str(a.guest_path)||!a.guest_path.startsWith('/')||
       !['ready','waiting','detached'].includes(a.device_state)||!Number.isSafeInteger(a.revision)||a.revision<1)fail('agent-config-unavailable',503);
    ids.add(a.id);return a;
  });
}
// Ephemeral FIFO: queue only authenticated, read-only work. No cached
// snapshots, secrets on disk, or replay of management operations.
export function createGuestReadQueue({workers=2,backlog=8,waitMs=2000}={}){
  let active=0;
  const waiting=[];
  const error=code=>Object.assign(Error(code),{status:429});
  function drain(){
    while(active<workers&&waiting.length){
      const job=waiting.shift();
      clearTimeout(job.timer);job.signal?.removeEventListener('abort',job.cancel);
      if(job.signal?.aborted||Date.now()>=job.deadline){job.reject(error('guest-read-queue-expired'));continue;}
      active++;
      Promise.resolve().then(job.task).then(job.resolve,job.reject).finally(()=>{active--;drain();});
    }
  }
  return {run(task,signal){
    if(signal?.aborted)return Promise.reject(error('guest-read-queue-expired'));
    if(active>=workers&&waiting.length>=backlog)return Promise.reject(error('guest-read-queue-full'));
    return new Promise((resolve,reject)=>{
      const job={task,resolve,reject,signal,deadline:Date.now()+waitMs};
      job.cancel=()=>{
        const i=waiting.indexOf(job);
        if(i<0)return;
        waiting.splice(i,1);clearTimeout(job.timer);signal?.removeEventListener('abort',job.cancel);
        reject(error('guest-read-queue-expired'));
      };
      job.timer=setTimeout(job.cancel,waitMs);
      signal?.addEventListener('abort',job.cancel,{once:true});
      waiting.push(job);drain();
    });
  }};
}

export function createGuestAgents({path,endpoint,writer,bundle,clock=()=>Date.now()}){
  if(!Buffer.isBuffer(bundle)||bundle.length<1||bundle.length>256*1024)fail('agent-bundle-invalid',503);
  const bundleSha256=hash(bundle);
  let rows=readState(path),adminBusy=false;
  const queue=createGuestReadQueue(),pulling=new Set();
  const read=async message=>{
    const started=Date.now();
    let r;
    try{r=await writer.guestRead(message);}
    catch{
      console.warn(JSON.stringify({event:'guest-reader-transport-failed',command:message.command,elapsed_ms:Date.now()-started}));
      fail("guest-reader-unavailable",503);
    }
    if(r.status!==200||Date.now()-started>5000)console.warn(JSON.stringify({
      event:'guest-reader-result',command:message.command,status:r.status,elapsed_ms:Date.now()-started}));
    if(r.status===429)fail("guest-reader-busy",429);
    return r;
  };
  const runtime=new Map();
  const find=vmid=>rows.find(r=>r.vmid===vmid);
  const resolveGuest=async(node,vmid)=>{
    // In a cluster use the fixed trusted anchor, not addresses supplied by a guest.
    const r=await read({command:'resolve-guest',node:writer.clusterCatalog?writer.anchor:node,vmid});
    const g=r.data?.guest;
    if(r.status!==200||r.data.ok!==true||!target(g?.node,g?.vmid)||g.vmid!==vmid||g.type!=='vm'||
       typeof g.guest_instance!=='string'||!TOKEN.test(g.guest_instance))fail('guest-instance-unavailable',503);
    return g;
  };
  const snapshot=async(g,metadata=false)=>{
    const r=await read({command:metadata?'guest-agent-catalog':'guest-agent-config',node:g.node,vmid:g.vmid});
    if(r.status!==200||r.data.ok!==true)fail('agent-config-unavailable',503);
    if(typeof r.data.guest_instance==='string'&&TOKEN.test(r.data.guest_instance)&&r.data.guest_instance!==g.guest_instance)fail('guest-instance-changed',metadata?409:401);
    if(r.data.guest_instance!==g.guest_instance)fail('agent-config-unavailable',503);
    return validatedConfig(r.data,g.vmid);
  };
  const status=a=>a?runtime.get(a.token_hash)??null:null;
  function replace(old,next){
    const updated=rows.filter(r=>r!==old);
    if(next)updated.push(next);
    saveState(path,updated);rows=updated;
    if(old&&(!next||old.token_hash!==next.token_hash))runtime.delete(old.token_hash);
  }
  function auth(header){
    const token=typeof header==='string'&&/^Bearer [a-f0-9]{64}$/.test(header)?header.slice(7):null;
    if(!token)fail('unauthorized',401);
    const digest=Buffer.from(hash(token),'hex');
    const a=rows.find(r=>timingSafeEqual(Buffer.from(r.token_hash,'hex'),digest));
    if(!a||!a.instance)fail('unauthorized',401);
    return a;
  }
  function current(a){const b=find(a.vmid);if(!b||b.token_hash!==a.token_hash||b.instance!==a.instance)fail('unauthorized',401);return b;}
  async function boundGuest(a){
    const g=await resolveGuest(a.node,a.vmid);
    current(a);
    if(g.guest_instance!==a.instance)fail('unauthorized',401);
    return g;
  }
  return {
    endpoint,
    async download(header,signal){const a=auth(header);await queue.run(()=>boundGuest(current(a)),signal);current(a);return bundle;},
    async admin(m){
      if(!obj(m)||!target(m.node,m.vmid)||!['inspect','enroll','rotate','revoke','set-policy'].includes(m.action))fail('invalid-agent-admin');
      if(!exact(m,m.action==='set-policy'?['action','node','vmid','attachment_id','settings']:['action','node','vmid']))fail('invalid-agent-admin');
      if(adminBusy)fail('agent-admin-busy',429);
      adminBusy=true;
      try{
        const old=find(m.vmid);
        if(m.action==='revoke'){if(old)replace(old,null);return {ok:true,enrolled:false,endpoint};}
        const {g,items}=await queue.run(async()=>{
          const g=await resolveGuest(m.node,m.vmid);
          if(g.node!==m.node)fail('guest-owner-changed',409);
          return {g,items:await snapshot(g,true)};
        });
        const bound=old?.instance===g.guest_instance;
        if(m.action==='inspect')return {ok:true,enrolled:!!old,requires_rotation:!!old&&!bound,endpoint,bundle_sha256:bundleSha256,settings:bound?old.policies:{},status:bound?status(old):null,attachments:items};
        if(m.action==='enroll'||m.action==='rotate'){
          if(m.action==='enroll'&&old)fail('agent-already-enrolled',409);
          if(m.action==='rotate'&&!old)fail('agent-not-enrolled',409);
          const token=randomBytes(32).toString('hex');
          replace(old,{node:g.node,vmid:m.vmid,instance:g.guest_instance,token_hash:hash(token),policies:bound?old.policies:{}});
          return {ok:true,enrolled:true,endpoint,bundle_sha256:bundleSha256,token};
        }
        if(!old||!bound||!ID.test(m.attachment_id??'')||!items.some(a=>a.id===m.attachment_id)||!policy(m.settings))fail('invalid-agent-policy');
        // Drop policies for removed catalog records; bounded persistent store.
        const policies=Object.fromEntries(Object.entries(old.policies).filter(([id])=>items.some(a=>a.id===id)));
        policies[m.attachment_id]=m.settings;
        replace(old,{...old,policies});
        return {ok:true,enrolled:true,endpoint,settings:policies};
      }finally{adminBusy=false;}
    },
    async configuration(header,signal){
      const a=auth(header),now=clock(),r=status(a);
      if(pulling.has(a.token_hash))fail('agent-config-in-progress',429);
      if(r?.pull_at&&now-r.pull_at<5000)fail('agent-rate-limited',429);
      pulling.add(a.token_hash);
      try{
        const items=await queue.run(async()=>{
          current(a);
          // In standalone the owner is the paired node itself. Snapshot
          // independently checks ownership and instance; avoid a separate RPC.
          const g=writer.clusterCatalog?await boundGuest(a):{node:a.node,vmid:a.vmid,guest_instance:a.instance};
          return snapshot(g);
        },signal);
        const b=current(a),latest=status(b);
        runtime.set(b.token_hash,{...latest,pull_at:clock(),last_seen:clock(),ids:items.map(i=>i.id),
          attachments:latest?.attachments?.filter(r=>items.some(i=>i.id===r.id))});
        return {schema_version:1,vmid:b.vmid,complete:true,attachments:items.map(i=>({...i,...(b.policies[i.id]??manual())}))};
      }finally{pulling.delete(a.token_hash);}
    },
    async submit(header,m,signal){
      const a=auth(header),r=status(a),now=clock();
      if(!r?.ids||!exact(m,['schema_version','attachments'])||m.schema_version!==1||!Array.isArray(m.attachments)||m.attachments.length>64)fail('invalid-agent-status');
      if(r.report_at&&now-r.report_at<4000)fail('agent-rate-limited',429);
      const seen=new Set();
      for(const x of m.attachments){
        if(!exact(x,['id','state'])||!ID.test(x.id??'')||!r.ids.includes(x.id)||seen.has(x.id)||!STATES.has(x.state))fail('invalid-agent-status');
        seen.add(x.id);
      }
      await queue.run(()=>boundGuest(current(a)),signal);
      const latest=status(current(a));
      if(latest?.report_at&&clock()-latest.report_at<4000)fail('agent-rate-limited',429);
      if(!latest?.ids||m.attachments.some(x=>!latest.ids.includes(x.id)))fail('invalid-agent-status');
      runtime.set(a.token_hash,{...latest,report_at:clock(),last_seen:clock(),attachments:m.attachments});
      return {ok:true};
    }
  };
}
export async function boundedBody(req,limit=32768){
  const length=Number(req.headers['content-length']);
  if(req.headers['content-type']!=='application/json'||req.headers['transfer-encoding']||!Number.isSafeInteger(length)||length<1||length>limit)fail('invalid-request-body');
  const chunks=[];let total=0;
  for await(const chunk of req){total+=chunk.length;if(total>limit)fail('request-too-large',413);chunks.push(chunk);}
  if(total!==length)fail('invalid-request-body');
  try{return JSON.parse(Buffer.concat(chunks));}catch{fail('invalid-json');}
}
export function createAgentServer(agents,enrollment=null){
  let active=0,enrollmentActive=0;
  const server=http.createServer({maxHeaderSize:4096,requestTimeout:10000,headersTimeout:5000},async(req,res)=>{
    const send=(status,data)=>{if(res.destroyed||res.writableEnded)return;res.writeHead(status,{'Content-Type':'application/json','Cache-Control':'no-store','X-Content-Type-Options':'nosniff'});res.end(JSON.stringify(data));};
    // Traefik liveness probe: exact path, no guest identity, broker call or
    // synchronization concurrency slot; never expose machine state.
    if(req.url==='/api/v1/health'){
      if(req.method!=='GET'){res.setHeader('Allow','GET');send(405,{error:'method-not-allowed'});return;}
      if(req.headers['transfer-encoding']||Number(req.headers['content-length']||0)!==0){send(400,{error:'invalid-request-body'});return;}
      send(200,{ok:true});return;
    }
    const nodeEnroll=req.url==='/api/v1/nodes/enrollment/redeem';
    const addressChallenge=req.url==='/api/v1/nodes/address/challenge', addressAnnounce=req.url==='/api/v1/nodes/address/announce';
    const rotationStage=req.url==='/api/v1/nodes/rotation/stage', rotationCommit=req.url==='/api/v1/nodes/rotation/commit';
    if(!((nodeEnroll||addressChallenge||addressAnnounce||rotationStage||rotationCommit)?enrollment:agents&&['/api/v1/agent/config','/api/v1/agent/status','/api/v1/agent/install.tar.gz'].includes(req.url))){send(404,{error:'not-found'});return;}
    if(req.headers.origin||req.headers.cookie){send(403,{error:'agent-request-required'});return;}
    const enrolling=nodeEnroll||addressChallenge||addressAnnounce||rotationStage||rotationCommit;
    if(enrolling?enrollmentActive>=2:active>=12){res.setHeader('Retry-After','3');send(429,{error:'busy'});return;}
    if(enrolling)enrollmentActive++;else active++;
    const abort=new AbortController();
    res.once('close',()=>abort.abort());
    const started=Date.now();
    try{
      if(rotationStage||rotationCommit){
        if(req.method!=='POST'){send(405,{error:'method-not-allowed'});return;}
        const body=await boundedBody(req,rotationStage?16384:4096);
        send(200,rotationStage?await enrollment.stageRotation(req.headers.authorization,body):await enrollment.commitRotation(req.headers.authorization,body));
      }else if(addressChallenge||addressAnnounce){
        if(req.method!=='POST'){send(405,{error:'method-not-allowed'});return;}
        const body=await boundedBody(req,4096);
        send(200,addressChallenge?enrollment.addressChallenge(body):await enrollment.announceAddress(body));
      }else if(nodeEnroll){
        if(req.method!=='POST'){send(405,{error:'method-not-allowed'});return;}
        send(200,await enrollment.redeem(req.headers.authorization,await boundedBody(req,16384)));
      }else if(req.url==='/api/v1/agent/install.tar.gz'&&req.method==='GET'&&!req.headers['transfer-encoding']&&Number(req.headers['content-length']||0)===0){
        const bundle=await agents.download(req.headers.authorization,abort.signal);
        res.writeHead(200,{'Content-Type':'application/gzip','Content-Length':bundle.length,'Content-Disposition':'attachment; filename="pveshare-guest-agent.tar.gz"','Cache-Control':'no-store','X-Content-Type-Options':'nosniff'});
        res.end(bundle);
      }else if(req.url.endsWith('/config')&&req.method==='GET'&&!req.headers['transfer-encoding']&&Number(req.headers['content-length']||0)===0)
        send(200,await agents.configuration(req.headers.authorization,abort.signal));
      else if(req.url.endsWith('/status')&&req.method==='POST')
        send(200,await agents.submit(req.headers.authorization,await boundedBody(req,16384),abort.signal));
      else send(405,{error:'method-not-allowed'});
    }catch(e){
      const status=[400,401,403,409,413,429,503].includes(e.status)?e.status:503;
      if(!res.destroyed&&(status===429||status===503))res.setHeader('Retry-After','5');
      if(status===429||status===503)console.warn(JSON.stringify({event:'machine-request-failed',status,elapsed_ms:Date.now()-started}));
      send(status,{error:e.status?e.message:'agent-unavailable'});
    }
    finally{if(enrolling)enrollmentActive--;else active--;}
  });
  server.maxConnections=16;server.keepAliveTimeout=2000;return server;
}
export function loadGuestAgents(writer,configDir='/etc/pveshare-web',stateDir='/var/lib/pveshare-web'){
  let c;
  try{c=JSON.parse(readFileSync(resolve(configDir,'guest-agent.json'),'utf8'));}catch(e){if(e.code==='ENOENT')return null;throw e;}
  if(!exact(c,['enabled','endpoint'])||c.enabled!==true||!writer)fail('agent-config-invalid',503);
  const u=new URL(c.endpoint);
  if(u.protocol!=='https:'||u.username||u.password||u.origin!==c.endpoint)fail('agent-endpoint-invalid',503);
  const bundlePath=fileURLToPath(new URL('./guest-agent.tar.gz',import.meta.url));
  const st=lstatSync(bundlePath);
  if(!st.isFile()||st.uid!==0||st.mode&0o022||st.size<1||st.size>256*1024)fail('agent-bundle-invalid',503);
  return createGuestAgents({path:resolve(stateDir,'guest-agents.json'),endpoint:u.origin,writer,bundle:readFileSync(bundlePath)});
}
