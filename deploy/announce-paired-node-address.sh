#!/usr/bin/env bash
# On-demand signed address refresh using the node's existing TLS key.
# Optional explicit new local IP rebinds only the node API, never guests or mounts.
set -Eeuo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
[[ $EUID == 0 && $# -ge 1 && $# -le 2 ]] || { echo 'Usage: bash deploy/announce-paired-node-address.sh HTTPS_MACHINE_ORIGIN [NEW_LOCAL_IPV4]' >&2; exit 2; }
sha256sum --quiet -c deploy/SHA256SUMS
[[ $(systemctl show pveshare-api.service -p User --value) == pveshare-api && $(systemctl show pveshare-api.service -p ExecStart --value) == *"--identity-dir"* ]] || { echo 'Paired node API required.' >&2; exit 1; }
/usr/bin/python3 -I - "$1" "${2:-}" <<'PY'
import ipaddress,json,os,pathlib,re,ssl,stat,subprocess,sys,tempfile,urllib.error,urllib.parse,urllib.request
endpoint,new=sys.argv[1:]
u=urllib.parse.urlsplit(endpoint)
if u.scheme!="https" or not u.hostname or u.username is not None or u.password is not None or endpoint!="https://"+u.netloc:
    raise SystemExit("Expected the trusted exact HTTPS machine origin.")
config=pathlib.Path("/etc/pveshare-api/api.conf")
key=pathlib.Path("/etc/pveshare-api/paired/node.key")
def private_read(path,limit,mask):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        st=os.fstat(stream.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid!=0 or st.st_mode & mask or st.st_nlink!=1 or st.st_size>limit:
            raise SystemExit("Unsafe node configuration or identity.")
        data=stream.read(limit+1)
        if len(data)>limit:raise SystemExit("Node config exceeds limit.")
        return data,st
raw,st=private_read(config,8192,0o022)
# Check without disclosing the key; OpenSSL reads only the fixed local path.
private_read(key,16384,0o077)
lines=raw.decode("utf-8").splitlines(keepends=True)
def config_value(name):
    values=[line[len(name)+1:].rstrip("\r\n") for line in lines if line.startswith(name+"=")]
    if len(values)!=1:raise SystemExit("Unexpected node API environment file.")
    return values[0]
node=config_value("PVESHARE_API_NODE")
old=config_value("PVESHARE_API_BIND")
port=config_value("PVESHARE_API_PORT")
if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}",node) or not port.isdecimal() or not 1024<=int(port)<=65535:
    raise SystemExit("Unexpected node identity or port.")
host=new or old
ip=ipaddress.IPv4Address(host)
private=[ipaddress.IPv4Network(n) for n in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")]
if str(ip)!=host or not any(ip in n for n in private):
    raise SystemExit("Use a local RFC1918 management IPv4 address.")
entries=json.loads(subprocess.check_output(["ip","-j","-4","addr","show"],timeout=10))
if not any(a.get("local")==host for e in entries for a in e.get("addr_info",[])):
    raise SystemExit("The proposed IP is not configured on this node. Configure networking first.")
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):raise urllib.error.HTTPError(endpoint,403,"Redirect refused",{},None)
client=urllib.request.build_opener(urllib.request.ProxyHandler({}),urllib.request.HTTPSHandler(context=ssl.create_default_context()),NoRedirect())
def post(path,body):
    req=urllib.request.Request(endpoint+path,data=json.dumps(body,separators=(",",":")).encode(),headers={"Content-Type":"application/json"},method="POST")
    try:
        with client.open(req,timeout=40) as response:
            data=response.read(4097)
            if len(data)>4096:raise ValueError()
            result=json.loads(data)
            if not isinstance(result,dict) or result.get("ok") is not True:raise ValueError()
            return result
    except urllib.error.HTTPError as e:
        code="request-rejected"
        try:
            v=json.loads(e.read(4096)).get("error")
            if isinstance(v,str) and re.fullmatch(r"[a-z0-9-]{1,80}",v):code=v
        except Exception:pass
        raise SystemExit(f"Address update failed: HTTP {e.code} ({code}). No WebApp trust change is assumed.")
    except (OSError,ValueError,urllib.error.URLError):
        raise SystemExit("Address update result uncertain; inspect the WebApp before retrying.")
if host!=old:
    print(f"Rebind only pveshare-api.service from {old} to {host}. Pause management operations first.",file=sys.stderr)
    try:
        with open("/dev/tty","r") as tty:
            print("Type UPDATE to proceed: ",end="",file=sys.stderr,flush=True)
            if tty.readline().strip()!="UPDATE":raise SystemExit("Cancelled.")
    except OSError:raise SystemExit("Interactive approval required for API rebind.")
    # Obtain a challenge only after confirmation and before modifying the service;
    # a fresh challenge will be obtained again after restart to avoid expiry.
    post("/api/v1/nodes/address/challenge",{"node":node})
    backup=pathlib.Path(tempfile.mkdtemp(prefix="pveshare-address-backup.",dir="/root"))
    (backup/"api.conf").write_bytes(raw)
    print("Original API config:",backup/"api.conf",flush=True)
    next_data="".join(("PVESHARE_API_BIND="+host+"\n") if line.startswith("PVESHARE_API_BIND=") else line for line in lines).encode()
    fd,tmp=tempfile.mkstemp(prefix=".api.conf.",dir=str(config.parent))
    try:
        with os.fdopen(fd,"wb") as stream:
            os.fchown(stream.fileno(),st.st_uid,st.st_gid);os.fchmod(stream.fileno(),stat.S_IMODE(st.st_mode));stream.write(next_data);stream.flush();os.fsync(stream.fileno())
        if private_read(config,8192,0o022)[0]!=raw:raise SystemExit("API configuration changed concurrently; refusing update.")
        os.replace(tmp,config)
    finally:
        try:os.unlink(tmp)
        except FileNotFoundError:pass
    try:subprocess.run(["systemctl","restart","pveshare-api.service"],check=True,timeout=120)
    except (subprocess.SubprocessError,OSError):raise SystemExit("API restart failed; inspect service and backup. No address announcement sent.")
if subprocess.run(["systemctl","is-active","--quiet","pveshare-api.service"],timeout=10).returncode:
    raise SystemExit("Node API is not active; inspect service before announcing.")
challenge=post("/api/v1/nodes/address/challenge",{"node":node})
nonce=challenge.get("nonce")
if not isinstance(nonce,str) or not re.fullmatch(r"[0-9a-f]{64}",nonce):raise SystemExit("Invalid WebApp challenge.")
message="\n".join(["pveshare-node-address-v1",endpoint,node,host,nonce,""]).encode()
signature=subprocess.run(["openssl","dgst","-sha256","-sign",str(key)],input=message,stdout=subprocess.PIPE,check=True,timeout=10).stdout.hex()
result=post("/api/v1/nodes/address/announce",{"node":node,"host":host,"nonce":nonce,"signature":signature})
if result.get("node")!=node or result.get("host")!=host or type(result.get("changed")) is not bool:
    raise SystemExit("Address update result uncertain; inspect the WebApp.")
print("Address confirmed:",node,host,"(updated)" if result["changed"] else "(already current)")
PY
