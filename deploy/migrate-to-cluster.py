"""Convert the original standalone Share Manager on a newly created singleton cluster.

No PVE cluster, guest, mount, credential, catalog or queue mutation is performed.
The operator creates the PVE cluster between --prepare and --apply.
"""
import argparse
import contextlib
import hashlib
import ipaddress
import http.client
import importlib.util
import secrets
import shlex
import ssl
import time
import re
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "v2"))
import config_manager as cm
import cluster_catalog as cc
import cluster_transaction as ct
import operation_queue as q
import queue_worker as qw
import attachment_manager as am
import credential_guard as cg

STATE = Path("/root/pveshare-cluster-migration")
HOST = Path("/opt/pveshare-api")
UNIT = Path("/etc/systemd/system")
WORKER = "pveshare-queue-worker.service"
BROKER = "pveshare-write-broker@.service"
DROP = UNIT / (BROKER + ".d")
API = "pveshare-api.service"
SOCKETS = ("pveshare-api-broker.socket", "pveshare-write-broker.socket", "pveshare-guest-reader.socket")
SERVICES = (API, *SOCKETS, WORKER)
TEMPLATES = ("pveshare-api-broker@.service", BROKER, "pveshare-guest-reader@.service")
WEB = "/etc/pveshare-web/nodes.json"
REG = "/var/lib/pveshare-web/registered-nodes.json"
PAIRED_STATE = "/var/lib/pveshare-web/paired-registered-nodes.json"
PAIRED_DIR = Path("/etc/pveshare-api/paired")
SECURITY_FILES = (
    "/etc/pveshare-web/node-trust.json", "/etc/pveshare-web/node-enrollment.json",
    "/etc/pveshare-web/admin-auth.enabled", "/var/lib/pveshare-web/admin-password.json",
    PAIRED_STATE, "/etc/pveshare-web/guest-agent.json",
    "/var/lib/pveshare-web/guest-agents.json", "/opt/pveshare-web/dashboard/guest-agent.tar.gz",
)
PAIRED_DROP = b"""[Service]
ExecStart=
ExecStart=/usr/bin/python3 -E -s -B /opt/pveshare-api/node_api_http.py --bind ${PVESHARE_API_BIND} --node ${PVESHARE_API_NODE} --port ${PVESHARE_API_PORT} --identity-dir ${CREDENTIALS_DIRECTORY} --enable-writes
LoadCredential=node.crt:/etc/pveshare-api/paired/node.crt
LoadCredential=node.key:/etc/pveshare-api/paired/node.key
LoadCredential=token.sha256:/etc/pveshare-api/paired/token.sha256
"""
CATALOG = cm.PVE_ROOT / "share-manager"
LOCAL = Path("/etc/share_manager")
API_CONF = Path("/etc/pveshare-api/api.conf")
ORIGINAL = b"/opt/pveshare-api/queue_worker.py run"
CLUSTERED = b"/opt/pveshare-api/cluster_preview_worker.py run --effects"
DROP_BYTES = b"[Service]\nEnvironment=PVESHARE_CLUSTER_CATALOG=1 PVESHARE_CLUSTER_EFFECTS=1\n"
MAX_FILE = 16 * 1024 * 1024
MAX_FILES = 10000
need = cm.require


def run(*args, data=None):
    return subprocess.run(args, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          check=True, timeout=120).stdout


def system(*args):
    return run("systemctl", *args).decode().strip()


def pct(ctid, *args):
    return run("pct", "exec", ctid, "--", *args)


def private_read(path, uid=0):
    st = path.lstat()
    need(stat.S_ISREG(st.st_mode) and st.st_uid == uid and not st.st_mode & 0o022
         and st.st_size <= MAX_FILE, "unsafe-file: " + str(path))
    return path.read_bytes()


def atomic(path, content, mode=0o600):
    fd, temp = tempfile.mkstemp(prefix=".migration-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(temp, mode)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def state_path():
    st = STATE.lstat()
    need(stat.S_ISDIR(st.st_mode) and st.st_uid == 0 and not st.st_mode & 0o077,
         "unsafe-migration-directory")
    return STATE


def read_state():
    return json.loads(private_read(state_path() / "state.json"))


def save_state(record):
    atomic(state_path() / "state.json", (json.dumps(record, sort_keys=True)+"\n").encode())


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def tree_hash(root):
    need(root.is_dir() and not root.is_symlink(), "missing-or-unsafe-tree: "+str(root))
    rows = {}
    for path in sorted(root.rglob("*")):
        st = path.lstat()
        need(not path.is_symlink() and (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)),
             "unexpected-tree-entry")
        need(len(rows) < MAX_FILES, "migration-tree-too-large")
        if stat.S_ISREG(st.st_mode):
            need(st.st_size <= MAX_FILE, "migration-file-too-large")
            rows[str(path.relative_to(root))] = digest(path.read_bytes())
        else:
            rows[str(path.relative_to(root))+"/"] = None
    return digest(json.dumps(rows, sort_keys=True).encode())


def single_scope(mode, node=None):
    scope = cc.scope()
    need(scope.mode == mode and scope.members == {scope.node}
         and (node is None or scope.node == node), "expected-original-single-node-"+mode)
    return scope


def clean_queue(listing):
    need(not listing["errors"] and all(r["state"]["status"] in
         ("succeeded", "failed", "blocked", "cancelled", "expired", "reviewed")
         for r in listing["operations"]), "queue-not-terminal-or-uncertain")


def snapshot(scope):
    # Require complete catalogs, including a single-node queue tree. No pending
    # or uncertain requests and no automatic registration waiting to be claimed.
    for name in ("shares","attachments","attachment-definitions","operations"):
        need((CATALOG/name).is_dir() and not (CATALOG/name).is_symlink(), "catalog-incomplete")
    need(all(p.name == scope.node for p in q.DIRECTORY.iterdir()), "foreign-node-queue")
    shares = cm.list_definitions(cm.DEFAULT_DIRECTORY)
    attachments = am.list_definitions()
    am.legacy_fingerprint()
    known = {s["id"] for s in shares}
    need(all(a["share_id"] in known for a in attachments), "orphan-attachment")
    need(all(set(s["nodes"]) <= {scope.node} for s in shares)
         and all(set(a.get("allowed_nodes", [scope.node])) <= {scope.node} for a in attachments),
         "foreign-node-assignment")
    def guard():
        return single_scope(scope.mode, scope.node).node
    store = q.Store(q.DIRECTORY, scope.node, guard, lambda:cm.list_definitions(cm.DEFAULT_DIRECTORY))
    listing = store.list()
    clean_queue(listing)
    need(not qw.possible_registration(scope.node, shares, attachments, listing["operations"]),
         "automatic-registration-pending")
    guard()
    return {"catalog":tree_hash(CATALOG), "local":tree_hash(LOCAL),
            "api_conf":digest(private_read(API_CONF))}


def cluster_config(raw):
    cfg = cm.strict_json(raw, 65536)
    need(isinstance(cfg,dict) and cfg.get("transport") in ("http","paired-https") and cfg.get("enable_writes") is True
         and cfg.get("enable_cluster_catalog",False) is False
         and cfg.get("enable_cluster_effects",False) is False, "not-standalone-webapp-config")
    need(cfg.get("transport")!="paired-https" or cfg.get("registration",{}).get("enabled") is not True, "legacy-registration-enabled")
    cfg.update(enable_cluster_catalog=True, enable_cluster_effects=True)
    return (json.dumps(cfg,sort_keys=True)+"\n").encode()


def origins(raw):
    data=json.loads(raw)
    out=data.get("write_origins",[data.get("write_origin")])
    need(isinstance(out,list) and out and all(isinstance(v,str) for v in out), "missing-origins")
    return out


def validate_ct(ctid, node):
    config = run("pct","config",ctid).decode().splitlines()
    need(all(v in config for v in ("tags: pveshare-web-bootstrap","hostname: pveshare-web","unprivileged: 1"))
         and run("pct","status",ctid).strip()==b"status: running", "unexpected-webapp-ct")
    need((cm.PVE_ROOT/"nodes"/node/"lxc"/(ctid+".conf")).is_file(), "ct-not-on-original-node")
    api = dict(l.split("=",1) for l in private_read(API_CONF).decode().splitlines() if l)
    need(api["PVESHARE_API_NODE"]==node and api["PVESHARE_API_PORT"]=="9080", "unexpected-api-config")
    host, client = (str(ipaddress.IPv4Address(api[k])) for k in ("PVESHARE_API_BIND","PVESHARE_API_CLIENT"))
    need(any(l.strip().startswith("inet "+client+"/") for l in pct(ctid,"ip","-4","addr","show").decode().splitlines()),
         "wrong-ct-ip")
    raw=pct(ctid,"sh","-ec",'test -f "$1" && test ! -L "$1" && test "$(stat -c %u "$1")" = 0 && cat "$1"','sh',WEB)
    decoded=cm.strict_json(raw,65536)
    if decoded.get("transport")=="paired-https":
        # Avoid a second Node process while the tiny WebApp CT is live.
        need(decoded.get("anchor")==node and isinstance(decoded.get("nodes"),list)
             and len(decoded["nodes"])==1 and decoded["nodes"][0].get("node")==node
             and decoded.get("registration",{}).get("enabled") is not True,
             "paired-webapp-not-original-single-node")
        return raw
    need(decoded.get("transport")=="http", "unsupported-migration-transport")
    # Legacy anonymous smoke is valid only for HTTP without admin auth.
    pct(ctid,"sh","-ec",'test ! -e /etc/pveshare-web/admin-auth.enabled && test ! -L /etc/pveshare-web/admin-auth.enabled && test ! -e /var/lib/pveshare-web/admin-password.json && test ! -L /var/lib/pveshare-web/admin-password.json && test ! -e /etc/pveshare-web/node-enrollment.json && test ! -L /etc/pveshare-web/node-enrollment.json && test ! -e /var/lib/pveshare-web/paired-registered-nodes.json && test ! -L /var/lib/pveshare-web/paired-registered-nodes.json')
    # Use existing Node registry/config validators, without opening a listener.
    js = """import {loadRegistry} from '/opt/pveshare-web/dashboard/node-registry.mjs';
import {validateConfig} from '/opt/pveshare-web/dashboard/node-client.mjs';
import {loadWriter} from '/opt/pveshare-web/dashboard/write-client.mjs';
import {readFileSync} from 'node:fs';
const raw=JSON.parse(readFileSync('/etc/pveshare-web/nodes.json','utf8'));
const reg=loadRegistry();const cfg=reg?reg.getConfig():validateConfig(raw);
if(!cfg||!loadWriter('/etc/pveshare-web',()=>cfg))process.exit(2);
console.log(JSON.stringify(cfg));"""
    cfg=json.loads(pct(ctid,"node","--input-type=module","-e",js))
    need(cfg=={"anchor":node,"nodes":[{"node":node,"host":host,"port":9080}]},
         "webapp-not-original-single-node")
    return raw


def paired_mode(raw):
    return json.loads(raw).get("transport")=="paired-https"


def security_snapshot(ctid, paired):
    if not paired:
        return {}
    need(PAIRED_DIR.is_dir() and not PAIRED_DIR.is_symlink()
         and PAIRED_DIR.stat().st_uid==0 and stat.S_IMODE(PAIRED_DIR.stat().st_mode)==0o700,
         "unsafe-paired-identity-directory")
    need(not os.path.lexists(PAIRED_DIR.parent/"rotation"), "local-rotation-pending")
    need({p.name for p in PAIRED_DIR.iterdir()}=={"node.crt","node.key","token.sha256"},
         "unexpected-paired-identity-files")
    for p in PAIRED_DIR.iterdir():
        st=p.lstat()
        need(stat.S_ISREG(st.st_mode) and st.st_uid==0 and stat.S_IMODE(st.st_mode)==0o600 and st.st_nlink==1,
             "unsafe-paired-identity-file")
    files=pct(ctid,"sh","-ec",'''
uid=$(id -u pveshare-web)
test -d /etc/pveshare-web && test ! -L /etc/pveshare-web && test "$(stat -c %u /etc/pveshare-web)" = 0
test -d /var/lib/pveshare-web && test ! -L /var/lib/pveshare-web && test "$(stat -c '%u:%a' /var/lib/pveshare-web)" = "$uid:700"
for p in "$@"; do
    if [ ! -e "$p" ] && [ ! -L "$p" ]; then echo "$p absent"; continue; fi
    test -f "$p" && test ! -L "$p" && test "$(stat -c %h "$p")" = 1
    mode=$(stat -c %a "$p")
    test "$(stat -c %s "$p")" -le 1048576
    case "$p" in
        /var/lib/pveshare-web/*) test "$(stat -c %u "$p")" = "$uid"; test $((0$mode & 077)) -eq 0 ;;
        *) test "$(stat -c %u "$p")" = 0; test $((0$mode & 022)) -eq 0 ;;
    esac
    printf '%s %s ' "$p" "$(stat -c '%u:%g:%a' "$p")"
    sum=$(sha256sum "$p")
    echo "${sum%% *}"
done
''',"sh",*SECURITY_FILES).decode().splitlines()
    entries=dict(line.split(" ",1) for line in files)
    need(set(entries)==set(SECURITY_FILES) and all(entries[p]!="absent" for p in
         (SECURITY_FILES[0],SECURITY_FILES[2],SECURITY_FILES[3])), "paired-admin-security-files-missing")
    need(entries[PAIRED_STATE]=="absent" or entries[SECURITY_FILES[1]]!="absent",
         "paired-registry-config-missing")
    return {"files":entries,"local_identity":tree_hash(PAIRED_DIR),
            "paired_drop":digest(private_read(UNIT/(API+".d")/"paired.conf"))}


def backup_security(ctid, security):
    if not security:
        return
    dest=STATE/"web-security"
    dest.mkdir(mode=0o700)
    for index, path in enumerate(SECURITY_FILES):
        entry=security["files"][path]
        if entry=="absent":
            continue
        out=dest/str(index)
        run("pct","pull",ctid,path,str(out))
        out.chmod(0o600)
        need(digest(private_read(out))==entry.split()[-1],"security-file-changed-during-backup")


def validate_paired_ct(ctid,node,connect=False):
    # Run in the stopped WebApp CT as the normal service account.
    # No browser password or secret in argv/output.
    api=dict(l.split("=",1) for l in private_read(API_CONF).decode().splitlines() if l)
    host=str(ipaddress.IPv4Address(api["PVESHARE_API_BIND"]))
    js="""import {readFileSync,existsSync} from 'node:fs';
import {createHash,X509Certificate} from 'node:crypto';
import {loadAdminAuth} from '/opt/pveshare-web/dashboard/server.mjs';
import {validateConfig,loadPairedTrust,requestPairedNode,DemandCollector} from '/opt/pveshare-web/dashboard/node-client.mjs';
import {loadWriter} from '/opt/pveshare-web/dashboard/write-client.mjs';
import {loadGuestAgents} from '/opt/pveshare-web/dashboard/guest-agents.mjs';
const [node,host,connect]=process.argv.slice(1);
const raw=JSON.parse(readFileSync('/etc/pveshare-web/nodes.json','utf8'));
if(raw.transport!=='paired-https'||raw.registration?.enabled===true||!loadAdminAuth())throw Error('paired-admin-required');
const path='/var/lib/pveshare-web/paired-registered-nodes.json';
if(existsSync(path)){
 const state=JSON.parse(readFileSync(path,'utf8'));
 if(!Array.isArray(state.nodes)||state.nodes.length||state.pending!=null)throw Error('non-singleton-or-pending-registry');
}
let registry=null,config,id;
if(existsSync('/etc/pveshare-web/node-enrollment.json')){
 const {loadPairedRegistry}=await import('/opt/pveshare-web/dashboard/paired-registry.mjs');
 registry=loadPairedRegistry();config=registry.getConfig();id=registry.getIdentity(node);
 if(registry.status(node).rotation_pending)throw Error('rotation-pending');
}else{
 if(existsSync(path))throw Error('registry-config-missing');
 config=validateConfig(raw);id=loadPairedTrust('/etc/pveshare-web',config.nodes).get(node);
}
if(config.anchor!==node||config.nodes.length!==1||config.nodes[0].node!==node||
 config.nodes[0].host!==host||config.nodes[0].port!==9080||!id)throw Error('incorrect-effective-endpoint');
const writer=loadWriter('/etc/pveshare-web',registry?.getConfig,registry?.getIdentity);
if(!writer)throw Error('writer-disabled');
loadGuestAgents(writer);
if(connect==='yes'){
 if(!writer.clusterCatalog||!writer.clusterEffects)throw Error('cluster-writer-gates-disabled');
 const collector=registry??new DemandCollector(config,(e,k)=>requestPairedNode(e,k,id,{timeoutMs:15000}));
 const d=await collector.collect('base');
 if(d.mode!=='clustered'||!d.roster_verified||d.expected_node_count!==1||d.current_node_count!==1)
   throw Error('cluster-inventory-unverified');
 const r=await writer.request({node,command:'catalog'});
 if(r.status!==200||r.data.ok!==true||!Array.isArray(r.data.shares))throw Error('cluster-catalog-unverified');
}
const hash=x=>createHash('sha256').update(x).digest('hex');
console.log(JSON.stringify({certificate:hash(new X509Certificate(id.ca).raw),token:hash(id.token)}));"""
    cmd="node --input-type=module -e "+shlex.quote(js)+" -- "+shlex.quote(node)+" "+shlex.quote(host)+" "+("yes" if connect else "no")
    actual=json.loads(pct(ctid,"su","-s","/bin/sh","-c",cmd,"pveshare-web"))
    cert=ssl.PEM_cert_to_DER_cert(private_read(PAIRED_DIR/"node.crt").decode())
    token=private_read(PAIRED_DIR/"token.sha256").decode().strip()
    need(re.fullmatch(r"[a-f0-9]{64}",token) and actual=={"certificate":digest(cert),"token":token},
         "effective-paired-identity-mismatch")


def registry(ctid):
    # Manual enrollment has no registry file.
    return pct(ctid,"sh","-ec",f'test ! -L {REG}; if test -e {REG}; then test -f {REG}; cat {REG}; fi')


def verify_payload(ctid):
    # Compare what is actually installed with the trusted checkout, not just
    # the repository manifest. Refuse mixed versions instead of upgrading here.
    for line in (ROOT/"deploy/SHA256SUMS").read_text().splitlines():
        expected, rel = line.split("  ",1)
        if rel.startswith("v2/") and not rel.startswith("v2/systemd/"):
            path=HOST/Path(rel).name
            need(digest(private_read(path))==expected, "installed-version-mismatch: "+rel)
        elif rel.startswith("webapp/") and rel not in ("webapp/install-webapp-lxc.sh","webapp/pveshare-web.openrc"):
            path="/opt/pveshare-web/dashboard/"+rel.removeprefix("webapp/")
            if rel=="webapp/paired-registry.mjs" and pct(ctid,"sh","-ec",'if test ! -e /etc/pveshare-web/node-enrollment.json && test ! -L /etc/pveshare-web/node-enrollment.json && test ! -e "$1" && test ! -L "$1"; then echo absent; fi',"sh",path).strip()==b"absent":
                continue
            actual=pct(ctid,"sha256sum",path).decode().split()[0]
            need(actual==expected, "installed-version-mismatch: "+rel)
    need(pct(ctid,"sha256sum","/etc/init.d/pveshare-web").decode().split()[0]
         ==digest((ROOT/"webapp/pveshare-web.openrc").read_bytes()), "unexpected-webapp-service")


def unit_preflight(paired=False):
    for name in (*SERVICES,*TEMPLATES):
        private_read(UNIT/name)
        need(system("show",name,"-p","FragmentPath","--value")==str(UNIT/name)
             if "@." not in name else True, "unexpected-unit-fragment")
        if paired and name==API:
            directory=UNIT/(API+".d")
            need(directory.is_dir() and not directory.is_symlink() and directory.stat().st_uid==0
                 and not directory.stat().st_mode&0o022 and {p.name for p in directory.iterdir()}=={"paired.conf"},
                 "unexpected-paired-override-directory")
            path=directory/"paired.conf"
            need(private_read(path)==PAIRED_DROP and system("show",name,"-p","DropInPaths","--value")==str(path),
                 "unexpected-paired-override")
        else:
            need(not os.path.lexists(UNIT/(name+".d")), "existing-unit-override")
            if "@." not in name:
                need(not system("show",name,"-p","DropInPaths","--value"), "existing-unit-override")
    need(not os.path.lexists(DROP), "existing-cluster-override")
    expected=(ROOT/"v2/systemd"/API).read_bytes().replace(b"/opt/pveshare-watcher/node_api.py ",b"/opt/pveshare-api/node_api_http.py ").replace(b"--port ${PVESHARE_API_PORT}",b"--port ${PVESHARE_API_PORT} --client-ip ${PVESHARE_API_CLIENT} --enable-writes").replace(b"Requires=pveshare-api-broker.socket",b"Requires=pveshare-api-broker.socket pveshare-write-broker.socket").replace(b"authenticated node read API",b"private HTTP node API")
    need(private_read(UNIT/API)==expected,"unexpected-api-unit")
    worker=private_read(UNIT/WORKER)
    installer=(ROOT/"deploy/install.sh").read_text()
    expected=installer.split("<<'UNIT'\n",1)[1].split("\nUNIT\n",1)[0]+"\n"
    need(worker==expected.encode() and worker.count(ORIGINAL)==1, "unexpected-worker-unit")
    for name in (*SOCKETS,*TEMPLATES):
        expected=(ROOT/"v2/systemd"/name).read_bytes().replace(b"/opt/pveshare-watcher/",b"/opt/pveshare-api/")
        need(private_read(UNIT/name)==expected, "unexpected-unit-content: "+name)
    return worker


def active_instances():
    return system("list-units","--no-legend","--plain","--state=activating,active,deactivating",
                  "pveshare-api-broker@*.service","pveshare-write-broker@*.service","pveshare-guest-reader@*.service")


def paused(ctid):
    for name in SERVICES:
        need(system("show",name,"-p","ActiveState","--value")=="inactive"
             and system("show",name,"-p","UnitFileState","--value")=="disabled", "service-not-paused: "+name)
    need(not active_instances(), "broker-instances-active")
    pct(ctid,"sh","-ec","test -x /etc/init.d/pveshare-web && ! rc-service pveshare-web status >/dev/null 2>&1 && test ! -e /etc/runlevels/default/pveshare-web && test ! -L /etc/runlevels/default/pveshare-web")


def start_standalone(ctid):
    single_scope("standalone")
    system("daemon-reload")
    system("enable","--now",*SERVICES)
    pct(ctid,"rc-update","add","pveshare-web","default")
    pct(ctid,"rc-service","pveshare-web","start")


def prepare(ctid):
    scope = single_scope("standalone")
    need(not os.path.lexists(STATE), "migration-backup-already-exists")
    verify_payload(ctid)
    raw=validate_ct(ctid,scope.node)
    paired=paired_mode(raw)
    worker=unit_preflight(paired)
    cluster_config(raw)
    security_snapshot(ctid,paired)
    for name in SERVICES:
        need(system("is-active",name)=="active" and system("is-enabled",name)=="enabled",
             "service-not-active-enabled: "+name)
    pct(ctid,"rc-service","pveshare-web","status")
    # Preflight before outage, then recheck after quiescence.
    with cm.local_writer_lock(q.LOCK):
        snapshot(scope)
    print("Restrict browser and machine ingress, including direct access, for the full maintenance window; no other Share Manager or PVE admin changes.")
    need(input("Type PREPARE to pause Share Manager before creating the cluster: ")=="PREPARE", "cancelled")
    STATE.mkdir(mode=0o700)
    try:
        pct(ctid,"rc-update","del","pveshare-web","default")
        pct(ctid,"rc-service","pveshare-web","stop")
        system("disable","--now",API,*SOCKETS)
        need(not active_instances(), "broker-instances-active; wait for requests to finish")
        # Holding the queue lock prevents a new worker claim while stopping it.
        # Do not terminate a running operation or an automatic registration.
        with cm.local_writer_lock(q.LOCK):
            snapshot(scope)
            system("disable","--now",WORKER)
        paused(ctid)
        with contextlib.ExitStack() as stack:
            for lock in (qw.WORKER_LOCK,*cg.LOCKS,q.LOCK):
                stack.enter_context(cm.local_writer_lock(lock))
            saved=snapshot(scope)
            need(validate_ct(ctid,scope.node)==raw, "webapp-config-changed")
            reg=registry(ctid)
            security=security_snapshot(ctid,paired)
            if paired:
                validate_paired_ct(ctid,scope.node)
            backup_security(ctid,security)
            atomic(STATE/"nodes.json",raw)
            atomic(STATE/"registered-nodes.json",reg)
            atomic(STATE/"worker.service",worker)
            with tarfile.open(STATE/"original.tar","x") as archive:
                for path in (CATALOG,LOCAL,API_CONF,*(UNIT/name for name in (*SERVICES,*TEMPLATES)),*((PAIRED_DIR,UNIT/(API+".d")) if paired else ())):
                    archive.add(path,arcname=str(path).lstrip("/"))
            need(saved==snapshot(scope) and security_snapshot(ctid,paired)==security, "state-changed-during-backup")
            save_state({"phase":"prepared","ctid":ctid,"node":scope.node,"snapshot":saved,
                        "web":digest(raw),"registry":digest(reg),"worker":digest(worker),"security":security})
    except Exception:
        # No cluster conversion or config change has occurred. Restore only if
        # still verified standalone; retain the private backup for inspection.
        try:
            start_standalone(ctid)
        except Exception:
            print("Could not restore standalone services; inspect before retrying.",file=sys.stderr)
        raise
    print("PREPARED: Share Manager paused. Create the new cluster on this original node only.")
    print("Backup:",STATE,"; then run --apply",ctid,"before adding other nodes.")


def verify_saved(ctid, record, mode):
    need(record["phase"]=="prepared" and record["ctid"]==ctid, "not-prepared-for-this-ct")
    scope=single_scope(mode,record["node"])
    verify_payload(ctid)
    paused(ctid)
    raw=private_read(STATE/"nodes.json")
    reg=private_read(STATE/"registered-nodes.json")
    worker=private_read(STATE/"worker.service")
    need(digest(raw)==record["web"] and digest(reg)==record["registry"] and digest(worker)==record["worker"],
         "backup-changed")
    paired=paired_mode(raw)
    need(validate_ct(ctid,scope.node)==raw and registry(ctid)==reg and unit_preflight(paired)==worker,
         "installed-configuration-changed")
    need(security_snapshot(ctid,paired)==record.get("security",{}),"security-configuration-changed")
    if paired:
        validate_paired_ct(ctid,scope.node)
    with contextlib.ExitStack() as stack:
        for lock in (qw.WORKER_LOCK,*cg.LOCKS,q.LOCK):
            stack.enter_context(cm.local_writer_lock(lock))
        need(snapshot(scope)==record["snapshot"], "catalog-or-local-data-changed")
    return scope,raw,worker


def put_web(ctid, raw):
    # Fixed destination, atomic replacement, existing ownership/mode.
    js="""const fs=require('node:fs');const p='/etc/pveshare-web/nodes.json';
const s=fs.lstatSync(p);if(!s.isFile()||s.uid!==0||s.mode&0o022)process.exit(2);
const t=p+'.migration-'+require('node:crypto').randomUUID();
try{fs.writeFileSync(t,fs.readFileSync(0),{flag:'wx',mode:0o600});fs.chownSync(t,s.uid,s.gid);
fs.chmodSync(t,s.mode&0o777);fs.renameSync(t,p);}finally{if(fs.existsSync(t))fs.unlinkSync(t);}"""
    # Private temporary input, unique per invocation; never put secrets or
    # config content in command-line arguments.
    path=WEB+".migration-input-"+secrets.token_hex(16)
    with tempfile.NamedTemporaryFile(dir=STATE) as temp:
        temp.write(raw);temp.flush()
        try:
            run("pct","push",ctid,temp.name,path,"--perms","0600")
            pct(ctid,"node","-e",js.replace("fs.readFileSync(0)","fs.readFileSync(process.argv[1])"),path)
        finally:
            pct(ctid,"rm","-f",path)


def verify_cluster_http(ctid, node, raw):
    spec=importlib.util.spec_from_file_location("migration_http",ROOT/"deploy/http-smoke-client.py")
    client=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(client)
    for origin in origins(raw):
        c=client.Client(ctid,node,origin)
        client.smoke(c,"read")
        health=c.call("/api/v1/health")
        need(health.get("cluster_catalog_enabled") is True and health.get("cluster_effects_enabled") is True,
             "cluster-webapp-gates-not-enabled")
        dashboard=c.call("/api/v1/dashboard")
        need(dashboard.get("mode")=="clustered" and dashboard.get("roster_verified") is True
             and dashboard.get("expected_node_count")==1 and dashboard.get("current_node_count")==1,
             "cluster-dashboard-not-verified")


def verify_paired_web_ready(ctid,node,raw,security):
    # Use only operational readiness and auth status. No browser password
    # crosses direct HTTP and no unauthenticated inventory request is made.
    spec=importlib.util.spec_from_file_location("migration_http",ROOT/"deploy/http-smoke-client.py")
    client=importlib.util.module_from_spec(spec);spec.loader.exec_module(client)
    c=client.Client(ctid,node,origins(raw)[0])
    for _ in range(20):
        try:
            status,body=c.request("/api/v1/auth/status")
            health=c.call("/api/v1/health")
            auth=json.loads(body)
            if (status==200 and auth=={"enabled":True,"authenticated":False}
                and health.get("configured") is True and health.get("write_enabled") is True
                and health.get("cluster_catalog_enabled") is True and health.get("cluster_effects_enabled") is True
                and (health.get("node_enrollment_enabled") is True)==(security["files"][SECURITY_FILES[1]]!="absent")
                and (health.get("guest_agent_enabled") is True)==(security["files"][SECURITY_FILES[5]]!="absent")):
                return
        except (OSError,http.client.HTTPException,ValueError,AssertionError):
            pass
        time.sleep(1)
    need(False,"paired-webapp-readiness-unverified")


def apply(ctid):
    record=read_state()
    scope,raw,worker=verify_saved(ctid,record,"clustered")
    check=ct.transact({"command":"check","node":scope.node})
    need(check.get("mode")=="clustered" and check.get("node")==scope.node,"native-lock-not-verified")
    clean_queue(ct.transact({"command":"queue-list","node":scope.node}))
    print("Confirm browser and machine ingress remain restricted and only the original node is present.")
    need(input("Type MIGRATE to enable experimental cluster Share Manager: ")=="MIGRATE","cancelled")
    verify_saved(ctid,record,"clustered")
    clean_queue(ct.transact({"command":"queue-list","node":scope.node}))
    # No worker runs until read-only verification and smoke succeed.
    record["phase"]="activating"
    save_state(record)
    worker_started=False
    try:
        DROP.mkdir(mode=0o755)
        atomic(DROP/"cluster.conf",DROP_BYTES,0o644)
        atomic(UNIT/WORKER,worker.replace(ORIGINAL,CLUSTERED).replace(b"standalone queue worker",b"cluster queue worker"),0o644)
        put_web(ctid,cluster_config(raw))
        system("daemon-reload")
        system("enable","--now",*SOCKETS,API)
        if paired_mode(raw):
            # Verify pinned node inventory and broker while WebApp is stopped;
            # no second Node runtime on the 64 MB CT.
            validate_paired_ct(ctid,scope.node,connect=True)
        pct(ctid,"rc-service","pveshare-web","start")
        if paired_mode(raw):
            verify_paired_web_ready(ctid,scope.node,raw,record['security'])
        else:
            verify_cluster_http(ctid,scope.node,raw)
        single_scope("clustered",scope.node)
        need(pct(ctid,"cat",WEB)==cluster_config(raw) and snapshot(scope)==record["snapshot"] and registry(ctid)==private_read(STATE/"registered-nodes.json")
             and security_snapshot(ctid,paired_mode(raw))==record.get("security",{}), "state-changed-during-activation")
        # Point of no automatic rollback: the cluster worker can now execute.
        worker_started=True
        system("enable","--now",WORKER)
        need(system("is-active",WORKER)=="active","cluster-worker-not-active")
        pct(ctid,"rc-update","add","pveshare-web","default")
        record["phase"]="completed"
        save_state(record)
    except Exception:
        if not worker_started:
            try:
                pct(ctid,"sh","-ec","if rc-service pveshare-web status >/dev/null 2>&1; then rc-service pveshare-web stop; fi")
                system("disable","--now",API,*SOCKETS)
                need(not active_instances(),"broker-instances-active")
                # Only restore config if no catalog/credential/queue changes
                # occurred. Keep services paused; standalone cannot run on PVE cluster.
                need(pct(ctid,"cat",WEB) in (raw,cluster_config(raw)) and snapshot(scope)==record["snapshot"] and registry(ctid)==private_read(STATE/"registered-nodes.json")
                     and security_snapshot(ctid,paired_mode(raw))==record.get("security",{}),"state-changed")
                put_web(ctid,raw)
                atomic(UNIT/WORKER,worker,0o644)
                (DROP/"cluster.conf").unlink(missing_ok=True)
                if DROP.exists():
                    DROP.rmdir()
                system("daemon-reload")
                record["phase"]="prepared"
                save_state(record)
                print("Configuration rolled back; services remain paused on clustered PVE. Retry --apply.",file=sys.stderr)
            except Exception:
                print("Activation interrupted; inspect paused services and backup; no automatic data restore.",file=sys.stderr)
        else:
            print("Cluster worker start attempted; do not revert config or replay operations. Inspect services and queue.",file=sys.stderr)
        raise
    print("PASS: existing WebApp and Share Manager converted to clustered mode. No guests or catalog rewritten.")
    print("Backup retained:",STATE,"; install additional nodes with deploy/install.sh --clustered-node.")


def cancel(ctid):
    record=read_state()
    verify_saved(ctid,record,"standalone")
    need(input("Type CANCEL to resume standalone services: ")=="CANCEL","cancelled")
    start_standalone(ctid)
    record["phase"]="cancelled"
    save_state(record)
    print("Standalone resumed; backup retained at",STATE)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    group=parser.add_mutually_exclusive_group(required=True)
    for phase in ("prepare","apply","cancel"):
        group.add_argument("--"+phase,action="store_const",const=phase,dest="phase")
    parser.add_argument("ctid")
    args=parser.parse_args()
    need(os.geteuid()==0 and sys.stdin.isatty() and am.VMID.fullmatch(args.ctid),"interactive-root-and-valid-ctid-required")
    with contextlib.ExitStack() as stack:
        stack.enter_context(cm.local_writer_lock(cm.LOCK_DIRECTORY/"cluster-migration.lock"))
        if os.path.lexists(PAIRED_DIR):
            stack.enter_context(cm.local_writer_lock(PAIRED_DIR.parent/".rotation.lock"))
        {"prepare":prepare,"apply":apply,"cancel":cancel}[args.phase](args.ctid)


if __name__=="__main__":
    try:
        main()
    except (cm.ConfigError, OSError, ValueError, KeyError, TypeError, AssertionError, IndexError, subprocess.SubprocessError) as exc:
        # Do not print captured subprocess output or credential-bearing data.
        print("Migration refused or interrupted:",str(exc) if isinstance(exc,cm.ConfigError) else type(exc).__name__,
              file=sys.stderr)
        raise SystemExit(1)
