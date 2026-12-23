"""Convert the original standalone Share Manager on a newly created singleton cluster.

No PVE cluster, guest, mount, credential, catalog or queue mutation is performed.
The operator creates the PVE cluster between --prepare and --apply.
"""
import argparse
import contextlib
import hashlib
import ipaddress
import importlib.util
import secrets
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
SOCKETS = ("pveshare-api-broker.socket", "pveshare-write-broker.socket")
SERVICES = (API, *SOCKETS, WORKER)
TEMPLATES = ("pveshare-api-broker@.service", BROKER)
WEB = "/etc/pveshare-web/nodes.json"
REG = "/var/lib/pveshare-web/registered-nodes.json"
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
    need(isinstance(cfg,dict) and cfg.get("transport")=="http" and cfg.get("enable_writes") is True
         and cfg.get("enable_cluster_catalog",False) is False
         and cfg.get("enable_cluster_effects",False) is False, "not-standalone-webapp-config")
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
    return pct(ctid,"cat",WEB)


def registry(ctid):
    # Manual enrollment has no registry file.
    return pct(ctid,"sh","-ec",f'if test -e {REG}; then test -f {REG}; cat {REG}; fi')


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
            actual=pct(ctid,"sha256sum",path).decode().split()[0]
            need(actual==expected, "installed-version-mismatch: "+rel)
    need(pct(ctid,"sha256sum","/etc/init.d/pveshare-web").decode().split()[0]
         ==digest((ROOT/"webapp/pveshare-web.openrc").read_bytes()), "unexpected-webapp-service")


def unit_preflight():
    for name in (*SERVICES,*TEMPLATES):
        private_read(UNIT/name)
        need(system("show",name,"-p","FragmentPath","--value")==str(UNIT/name)
             if "@." not in name else True, "unexpected-unit-fragment")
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
                  "pveshare-api-broker@*.service","pveshare-write-broker@*.service")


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
    worker=unit_preflight()
    raw=validate_ct(ctid,scope.node)
    cluster_config(raw)
    for name in SERVICES:
        need(system("is-active",name)=="active" and system("is-enabled",name)=="enabled",
             "service-not-active-enabled: "+name)
    pct(ctid,"rc-service","pveshare-web","status")
    # Preflight before outage, then recheck after quiescence.
    with cm.local_writer_lock(q.LOCK):
        snapshot(scope)
    print("Restrict browser ingress for the full maintenance window; no other Share Manager or PVE admin changes.")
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
            atomic(STATE/"nodes.json",raw)
            atomic(STATE/"registered-nodes.json",reg)
            atomic(STATE/"worker.service",worker)
            with tarfile.open(STATE/"original.tar","x") as archive:
                for path in (CATALOG,LOCAL,API_CONF,*(UNIT/name for name in (*SERVICES,*TEMPLATES))):
                    archive.add(path,arcname=str(path).lstrip("/"))
            need(saved==snapshot(scope), "state-changed-during-backup")
            save_state({"phase":"prepared","ctid":ctid,"node":scope.node,"snapshot":saved,
                        "web":digest(raw),"registry":digest(reg),"worker":digest(worker)})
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
    need(validate_ct(ctid,scope.node)==raw and registry(ctid)==reg and unit_preflight()==worker,
         "installed-configuration-changed")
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


def apply(ctid):
    record=read_state()
    scope,raw,worker=verify_saved(ctid,record,"clustered")
    check=ct.transact({"command":"check","node":scope.node})
    need(check.get("mode")=="clustered" and check.get("node")==scope.node,"native-lock-not-verified")
    clean_queue(ct.transact({"command":"queue-list","node":scope.node}))
    print("Confirm browser ingress remains restricted and only the original node is present.")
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
        pct(ctid,"rc-service","pveshare-web","start")
        verify_cluster_http(ctid,scope.node,raw)
        single_scope("clustered",scope.node)
        need(snapshot(scope)==record["snapshot"] and registry(ctid)==private_read(STATE/"registered-nodes.json"),
             "state-changed-during-activation")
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
                need(snapshot(scope)==record["snapshot"] and registry(ctid)==private_read(STATE/"registered-nodes.json"),"state-changed")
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
    with cm.local_writer_lock(cm.LOCK_DIRECTORY/"cluster-migration.lock"):
        {"prepare":prepare,"apply":apply,"cancel":cancel}[args.phase](args.ctid)


if __name__=="__main__":
    try:
        main()
    except (cm.ConfigError, OSError, ValueError, KeyError, TypeError, AssertionError, IndexError, subprocess.SubprocessError) as exc:
        # Do not print captured subprocess output or credential-bearing data.
        print("Migration refused or interrupted:",str(exc) if isinstance(exc,cm.ConfigError) else type(exc).__name__,
              file=sys.stderr)
        raise SystemExit(1)
