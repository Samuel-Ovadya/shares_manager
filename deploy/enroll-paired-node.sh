#!/usr/bin/env bash
# Submit an offline-paired node identity using a one-time WebUI invitation.
set -Eeuo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
[[ $EUID == 0 && $# == 1 && -t 0 ]] || { echo 'Usage: bash deploy/enroll-paired-node.sh https://machine-endpoint' >&2; exit 2; }
sha256sum --quiet -c deploy/SHA256SUMS
systemctl is-active --quiet pveshare-api.service
[[ $(systemctl show pveshare-api.service -p ExecStart --value) == *"--identity-dir"* ]] || { echo 'Activate paired HTTPS on this node first.' >&2; exit 1; }
python3 -I - "$1" <<'PY'
import getpass, hashlib, json, os, pathlib, re, ssl, stat, sys, urllib.error, urllib.parse, urllib.request
endpoint=sys.argv[1]
u=urllib.parse.urlsplit(endpoint)
if u.scheme!="https" or not u.hostname or u.username is not None or u.password is not None or endpoint!="https://"+u.netloc:
    raise SystemExit("Expected a trusted HTTPS machine origin.")
def read_private(path,limit):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as f:
        s=os.fstat(f.fileno())
        if not stat.S_ISREG(s.st_mode) or s.st_uid or s.st_mode & 0o077 or s.st_size>limit:
            raise SystemExit("Unsafe pairing file or node identity.")
        data=f.read(limit+1)
        if len(data)>limit: raise SystemExit("Pairing file too large.")
        return data
print("Private pairing export path (/root/pveshare-node-pair...): ",end="",file=sys.stderr,flush=True)
with open("/dev/tty","r") as tty:
    path=tty.readline().strip()
p=pathlib.Path(path)
if p.parent!=pathlib.Path("/root") or not re.fullmatch(r"pveshare-node-pair\.[A-Za-z0-9]+",p.name):
    raise SystemExit("Expected the private export from prepare-node.")
raw=read_private(p,16384)
data=json.loads(raw)
if set(data)!={"node","host","port","certificate","token"} or not isinstance(data["token"],str) or not re.fullmatch(r"[0-9a-f]{64}",data["token"]):
    raise SystemExit("Invalid pairing export.")
if data["certificate"].encode()!=read_private("/etc/pveshare-api/paired/node.crt",8192) or hashlib.sha256(data["token"].encode()).hexdigest()!=read_private("/etc/pveshare-api/paired/token.sha256",128).decode().strip():
    raise SystemExit("Pairing export does not match this node's active identity.")
invite=getpass.getpass("Paste the one-time node invitation: ")
if not re.fullmatch(r"[0-9a-f]{64}",invite): raise SystemExit("Invalid invitation.")
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        raise urllib.error.HTTPError(endpoint,403,"Redirect refused",{},None)
client=urllib.request.build_opener(urllib.request.ProxyHandler({}),urllib.request.HTTPSHandler(context=ssl.create_default_context()),NoRedirect())
request=urllib.request.Request(endpoint+"/api/v1/nodes/enrollment/redeem",data=raw,headers={"Content-Type":"application/json","Authorization":"Bearer "+invite},method="POST")
try:
    with client.open(request,timeout=40) as response:
        reply=json.loads(response.read(4097))
        if reply.get("ok") is not True or reply.get("node")!=data["node"] or reply.get("enrolled") is not True:
            raise SystemExit("Enrollment not confirmed; inspect the WebApp.")
except urllib.error.HTTPError as e:
    code="enrollment-rejected"
    try:
        v=json.loads(e.read(4096)).get("error")
        if isinstance(v,str) and re.fullmatch(r"[a-z0-9-]{1,80}",v):code=v
    except Exception:pass
    raise SystemExit(f"Enrollment failed: HTTP {e.code} ({code}). Inspect WebApp status; issue a fresh invitation if needed.")
except (OSError,ValueError,urllib.error.URLError):
    raise SystemExit("Enrollment result uncertain; inspect WebApp status before issuing a fresh invitation.")
print("Enrollment confirmed for",data["node"])
print("Retain the pairing export only in protected storage while recovery is required.")
PY
