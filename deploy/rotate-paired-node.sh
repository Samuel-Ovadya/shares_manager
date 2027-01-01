#!/usr/bin/env bash
# Operator-supervised, resumable paired node identity rotation.
set -Eeuo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
[[ $EUID == 0 && $# == 1 ]] || { echo 'Usage: bash deploy/rotate-paired-node.sh HTTPS_MACHINE_ORIGIN|--resume' >&2; exit 2; }
sha256sum --quiet -c deploy/SHA256SUMS
[[ -d /etc/pveshare-api && ! -L /etc/pveshare-api && $(stat -c '%u:%a' /etc/pveshare-api) == 0:700 ]] || { echo 'Unsafe node configuration directory.' >&2; exit 1; }
[[ $(systemctl show pveshare-api.service -p User --value) == pveshare-api && $(systemctl show pveshare-api.service -p ExecStart --value) == *"--identity-dir"* ]] || { echo 'Paired node API required.' >&2; exit 1; }
/usr/bin/python3 -I - "$1" <<'PY'
import fcntl,getpass,hashlib,json,os,pathlib,re,secrets,shutil,ssl,stat,subprocess,sys,tempfile,urllib.error,urllib.parse,urllib.request
root=pathlib.Path("/etc/pveshare-api")
paired=root/"paired"
txn=root/"rotation"
unit="pveshare-api.service"
def die(message):raise SystemExit(message)
def check_dir(path):
    s=path.lstat()
    if not stat.S_ISDIR(s.st_mode) or s.st_uid or stat.S_IMODE(s.st_mode)!=0o700:die("Unsafe rotation directory.")
def read(path,limit=16384,mask=0o077):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as f:
        s=os.fstat(f.fileno())
        if not stat.S_ISREG(s.st_mode) or s.st_uid or s.st_mode&mask or s.st_nlink!=1 or s.st_size>limit:die("Unsafe rotation artifact.")
        data=f.read(limit+1)
        if len(data)>limit:die("Rotation artifact too large.")
        return data
def write(path,data):
    with path.open("xb") as f:
        f.write(data);f.flush();os.fsync(f.fileno())
def syncdir(path):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY)
    try:os.fsync(fd)
    finally:os.close(fd)
def run(args,timeout=120,**kwargs):
    return subprocess.run(args,check=True,timeout=timeout,**kwargs)
def endpoint_ok(endpoint):
    u=urllib.parse.urlsplit(endpoint)
    return u.scheme=="https" and u.hostname and u.username is None and u.password is None and endpoint=="https://"+u.netloc
def hex64(s):return isinstance(s,str) and re.fullmatch(r"[0-9a-f]{64}",s) is not None
def digest(data):return hashlib.sha256(data).hexdigest()
def check_identity(path):
    check_dir(path)
    for name in ("node.crt","node.key","token.sha256"):read(path/name)
def confirm():
    with open("/dev/tty","r") as tty:
        print("Pause management activity. Only the node API restarts. Type ROTATE: ",end="",file=sys.stderr,flush=True)
        if tty.readline().strip()!="ROTATE":die("Cancelled.")
# Keep the same lock for the whole invocation, including the network exchange.
lockfd=os.open(root/".rotation.lock",os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
ls=os.fstat(lockfd)
if not stat.S_ISREG(ls.st_mode) or ls.st_uid or ls.st_mode&0o077 or ls.st_nlink!=1:die("Unsafe rotation lock.")
try:fcntl.flock(lockfd,fcntl.LOCK_EX|fcntl.LOCK_NB)
except BlockingIOError:die("Another rotation helper is running.")
cfg=read(root/"api.conf",8192,0o022).decode()
nodes=[line.split("=",1)[1] for line in cfg.splitlines() if line.startswith("PVESHARE_API_NODE=")]
if len(nodes)!=1 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}",nodes[0]):die("Invalid node configuration.")
node=nodes[0]
resume=sys.argv[1]=="--resume"
if resume:
    check_dir(txn)
    meta=json.loads(read(txn/"meta.json",32768))
    if meta.get("node")!=node or not endpoint_ok(meta.get("endpoint","")) or not hex64(meta.get("ticket")):die("Invalid saved rotation.")
    confirm()
else:
    if os.path.lexists(txn):die("Existing transaction. Use --resume; do not overwrite it.")
    endpoint=sys.argv[1]
    if not endpoint_ok(endpoint):die("Expected exact trusted HTTPS machine origin.")
    check_identity(paired)
    run(["systemctl","is-active","--quiet",unit],10)
    confirm()
    with open("/dev/tty","r") as tty:
        ticket=getpass.getpass("Rotation invitation: ",stream=sys.stderr)
    if not hex64(ticket):die("Invalid invitation.")
    work=pathlib.Path(tempfile.mkdtemp(prefix=".rotation.",dir=root))
    try:
        new=work/"new";new.mkdir(mode=0o700)
        run(["openssl","req","-x509","-newkey","rsa:2048","-nodes","-sha256","-days","825",
             "-subj","/CN=pveshare-node.invalid","-addext","subjectAltName=DNS:pveshare-node.invalid",
             "-addext","basicConstraints=critical,CA:FALSE","-addext","keyUsage=critical,digitalSignature,keyEncipherment",
             "-addext","extendedKeyUsage=serverAuth","-keyout",str(new/"node.key"),"-out",str(new/"node.crt")],
             stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for file in (new/"node.key",new/"node.crt"):
            file.chmod(0o600)
            with file.open("rb") as f:os.fsync(f.fileno())
        token=secrets.token_hex(32)
        write(new/"token.sha256",(digest(token.encode())+"\n").encode())
        cert=read(new/"node.crt").decode()
        msg="\n".join(["pveshare-node-rotation-v1",endpoint,node,ticket,digest(cert.encode()),digest(token.encode()),""]).encode()
        signature=run(["openssl","dgst","-sha256","-sign",str(paired/"node.key")],10,input=msg,stdout=subprocess.PIPE).stdout.hex()
        meta={"node":node,"endpoint":endpoint,"ticket":ticket,"certificate":cert,"token":token,"signature":signature,
              "old_cert_hash":digest(read(paired/"node.crt"))}
        write(work/"meta.json",json.dumps(meta).encode())
        syncdir(new);syncdir(work);os.rename(work,txn);syncdir(root)
    finally:
        if work.exists():shutil.rmtree(work)
endpoint=meta["endpoint"];ticket=meta["ticket"]
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):raise urllib.error.HTTPError(endpoint,403,"Redirect refused",{},None)
client=urllib.request.build_opener(urllib.request.ProxyHandler({}),urllib.request.HTTPSHandler(context=ssl.create_default_context()),NoRedirect())
def post(action,body,flag):
    req=urllib.request.Request(endpoint+"/api/v1/nodes/rotation/"+action,data=json.dumps(body,separators=(",",":")).encode(),
        headers={"Content-Type":"application/json","Authorization":"Bearer "+ticket},method="POST")
    try:
        with client.open(req,timeout=45) as response:
            data=response.read(4097)
            if len(data)>4096:raise ValueError()
            d=json.loads(data)
            if not isinstance(d,dict) or d.get("ok") is not True or d.get("node")!=node or d.get(flag) is not True:raise ValueError()
    except urllib.error.HTTPError as e:
        code="request-rejected"
        try:
            v=json.loads(e.read(4096)).get("error")
            if isinstance(v,str) and re.fullmatch(r"[a-z0-9-]{1,80}",v):code=v
        except Exception:pass
        die(f"Rotation {action} rejected: HTTP {e.code} ({code}). Transaction retained; inspect before retrying.")
    except (OSError,ValueError,urllib.error.URLError):
        die(f"Rotation {action} result uncertain. Transaction retained; use --resume.")
old=txn/"old";new=txn/"new";marker=txn/"staged"
if not os.path.lexists(marker):
    check_identity(paired);check_identity(new)
    if digest(read(paired/"node.crt"))!=meta["old_cert_hash"] or os.path.lexists(old):die("Unexpected identity state.")
    post("stage",{k:meta[k] for k in ("node","certificate","token","signature")},"staged")
    write(marker,b"staged\n");syncdir(txn)
else:
    if read(marker,32)!=b"staged\n":die("Invalid rotation marker.")
expected=digest(meta["certificate"].encode())
# Atomic same-filesystem renames. A crash between them leaves a recoverable
# stopped API, never a partial key/certificate pair or plaintext fallback.
if os.path.lexists(new):
    check_identity(new)
    if digest(read(new/"node.crt"))!=expected or read(new/"token.sha256").strip()!=digest(meta["token"].encode()).encode():die("Replacement identity changed.")
    if os.path.lexists(paired):
        check_identity(paired)
        if os.path.lexists(old) or digest(read(paired/"node.crt"))!=meta["old_cert_hash"]:die("Unexpected current identity.")
        run(["systemctl","stop",unit])
        os.rename(paired,old);syncdir(root);syncdir(txn)
    else:
        check_identity(old)
        if digest(read(old/"node.crt"))!=meta["old_cert_hash"]:die("Unexpected original identity.")
        run(["systemctl","stop",unit])
    os.rename(new,paired);syncdir(root);syncdir(txn)
check_identity(paired);check_identity(old)
if digest(read(paired/"node.crt"))!=expected or read(paired/"token.sha256").strip()!=digest(meta["token"].encode()).encode():die("Unexpected activated identity.")
run(["systemctl","start",unit])
run(["systemctl","is-active","--quiet",unit],10)
post("commit",{"node":node},"rotated")
# Only remove recovery material after a definitive, authenticated commit receipt.
done=root/(".rotation-complete."+secrets.token_hex(8))
os.rename(txn,done);syncdir(root)
shutil.rmtree(done);syncdir(root)
print("Node identity rotation confirmed:",node)
PY
