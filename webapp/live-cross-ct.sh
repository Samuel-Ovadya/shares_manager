#!/usr/bin/env bash
# Standalone cross-CT read-only pilot; existing watcher/worker remain active.
set -Eeuo pipefail
umask 077
[[ $EUID == 0 && -t 0 && $# == 2 ]] || { echo "Usage (interactive root): bash live-cross-ct.sh CTID NODE_MANAGEMENT_IPV4"; exit 1; }
ctid=$1
bind=$2
[[ $ctid =~ ^[1-9][0-9]{1,8}$ ]]
/usr/bin/python3 - "$bind" <<'PYIP'
import ipaddress,sys
a=ipaddress.IPv4Address(sys.argv[1])
assert not (a.is_loopback or a.is_unspecified or a.is_multicast or a.is_link_local)
PYIP
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
cd "$here"
sha256sum -c - <<'CLIENTHASH'
6f768aa5318760999b61a37421d486384ccdf9af4e3fcbc36c303de10501593b  install-webapp-lxc.sh
7bb826a1db7ae73300a7174f9adbadf3cdd3adf81f9f246a5ea98adb36ad1937  node-client.mjs
af079583a2ffcec6dfb8766acb81e9428d2b4681b7afe1a2b0f00f53b274562e  live-client.mjs
CLIENTHASH
bash "$here/install-webapp-lxc.sh" --verify "$ctid"
pct exec "$ctid" -- /bin/sh -ec '
    for p in /opt/pveshare-web/client-pilot /etc/pveshare-web/client-pilot; do
        test ! -e "$p" && test ! -L "$p"
    done'

commit=3548a3a316cb99de44ebdb4469c8c345865e1969
installed_dest=/opt/pveshare-watcher
dest=/opt/pveshare-api-pilot
conf=/etc/pveshare-api
units=/etc/systemd/system
api=pveshare-api.service
sock=pveshare-api-broker.socket
account=pveshare-api
[[ -d $installed_dest && ! -L $installed_dest ]]
for command in curl openssl systemctl systemd-analyze /usr/bin/python3 sha256sum runuser useradd userdel groupdel getent findmnt dpkg-query ps; do
    command -v "$command" >/dev/null || { echo "Missing prerequisite: $command"; exit 1; }
done
# Never overwrite a prior installation, unit override, socket, or account.
for p in "$conf" /run/pveshare-api "$dest" "$installed_dest"/node_api{,_broker,_protocol}.py \
    "$units"/pveshare-api{.service,-broker.socket,-broker@.service}; do
    [[ ! -e $p && ! -L $p ]] || { echo "Existing path; refusing pilot: $p"; exit 1; }
done
for unit in "$api" "$sock"; do
    [[ $(systemctl show "$unit" -p LoadState --value) == not-found ]] || {
        echo "Existing unit; refusing pilot: $unit"; exit 1; }
done
# Include template and drop-in checks across the systemd search path.
while IFS= read -r directory; do
    for unit in "$api" "$sock" pveshare-api-broker@.service; do
        for p in "$directory/$unit" "$directory/$unit.d"; do
            [[ ! -e $p && ! -L $p ]] || { echo "Existing unit or override: $p"; exit 1; }
        done
    done
done < <(systemd-analyze unit-paths)
if getent passwd "$account" >/dev/null || getent group "$account" >/dev/null; then
    echo "Existing API account/group; refusing disposable pilot"; exit 1
fi
# No package installations by this script. A distro-managed HTTP runtime is a prerequisite.
if ! /usr/bin/python3 -E -s -c 'import uvicorn,h11; print("Uvicorn",uvicorn.__version__,"h11",h11.__version__); assert uvicorn.__file__.startswith("/usr/lib/python3/dist-packages/") and h11.__file__.startswith("/usr/lib/python3/dist-packages/")'; then
    echo "Review apt-cache policy python3-uvicorn python3-h11 and apt-get -s install --no-install-recommends python3-uvicorn."
    echo "Install approved security-maintained distro packages separately, then rerun."
    exit 1
fi
dpkg-query -W python3-uvicorn python3-h11
for file in /opt "$installed_dest" "$installed_dest"/*.py; do
    [[ ! -L $file && $(stat -c %u "$file") == 0 ]]
    mode=$(stat -c %a "$file")
    (( (8#$mode & 022) == 0 )) || { echo "Unsafe installed module path: $file"; exit 1; }
done
cd "$installed_dest"
read -r installed_watcher _ < <(sha256sum watcher.py)
case "$installed_watcher" in
    b1edae4ab503d97f62dea65b5e0c87248260f7bfa7dd37fb8554f169e7efad94)
        echo "Known installed standalone watcher revision; pilot will stage the newer observer privately." ;;
    285715cd285478842cc4cec9a752ab39d76cf57c28dc8a1e88b34acc3dc691be)
        echo "Installed watcher matches API baseline; pilot still uses verified private copy." ;;
    *) echo "Unknown installed watcher digest: $installed_watcher; refusing pilot"; exit 1 ;;
esac
sha256sum -c - <<'BASELINE'
c540e394f46fe768a885be76a2b76be45ea4f62b3809f7a30adf83186a6cd7d1  config_manager.py
96bdeebb75d6af26a7e9191d79595b2b215da91ab33efa23eb2f2cdb34c89935  attachment_manager.py
94cedb013f7e1fae144e94b018b38839b08402cc11680914b27fcf93173fda7f  credential_guard.py
BASELINE
cli=$(/usr/bin/python3 -B -c 'import watcher; print(watcher.trusted_cli())')
printf '%s  %s\n' fc8b651f9634c14300e8b511f7a7eb135c796a3b106c03ebdc83926b9f3d8ac9 "$cli" | sha256sum -c -
node=$(/usr/bin/python3 -B -c 'import config_manager as c; print(c.check_standalone())')
echo "Standalone node: $node. Temporary management-IP API on $bind:9443, disposable TLS certificates and system account; CT $ctid."
echo "Existing watcher/worker stay running. No mounts, credentials, guests, catalog or queue changes."
echo "Verify the installed distro package security status (including h11) before proceeding."
echo "Before proceeding, confirm existing firewall policy allows CT $ctid to reach $bind:9443 and denies other remote sources. No firewall/network changes are made."
read -rp 'No concurrent admin/guest changes/queue requests; packages and firewall reviewed. Type TEST: ' confirm
[[ $confirm == TEST ]]
tmp=$(mktemp -d /root/pveshare-api-live.XXXXXX)
created_account=0 created_conf=0 created_stage=0 installed=0 started=0 ct_code=0 ct_conf=0
cleanup(){
    local rc=$? cleanup_failed=0
    trap - EXIT
    set +e
    if ((ct_conf)); then
        pct exec "$ctid" -- rm -rf -- /etc/pveshare-web/client-pilot || cleanup_failed=1
    fi
    if ((ct_code)); then
        pct exec "$ctid" -- rm -rf -- /opt/pveshare-web/client-pilot || cleanup_failed=1
    fi
    if ((started)); then
        systemctl stop "$api" "$sock" || cleanup_failed=1
        # Stop only this pilot's activated instances, never the existing watcher or worker.
        systemctl stop 'pveshare-api-broker@*.service' 2>/dev/null || true
        [[ $(systemctl is-active "$api" 2>/dev/null) != active && $(systemctl is-active "$sock" 2>/dev/null) != active ]] || cleanup_failed=1
        [[ -z $(systemctl list-units 'pveshare-api-broker@*.service' --state=running,activating,deactivating --no-legend --plain) ]] || cleanup_failed=1
    fi
    if ((installed)) && ((cleanup_failed == 0)); then
        rm -f -- "$units"/pveshare-api{.service,-broker.socket,-broker@.service} || cleanup_failed=1
        systemctl daemon-reload || cleanup_failed=1
    fi
    cd /root || cleanup_failed=1
    if ((created_stage)) && ((cleanup_failed == 0)); then rm -rf -- "$dest" || cleanup_failed=1; fi
    if ((created_conf)) && ((cleanup_failed == 0)); then rm -rf -- "$conf" || cleanup_failed=1; fi
    if ((created_account)) && ((cleanup_failed == 0)); then
        userdel "$account" || cleanup_failed=1
        if getent group "$account" >/dev/null; then groupdel "$account" || cleanup_failed=1; fi
    fi
    # Disposable private keys are never retained in evidence.
    rm -rf -- "$tmp/tls" || cleanup_failed=1
    if ((cleanup_failed)); then echo "FAIL: pilot cleanup requires inspection: $tmp" >&2; exit 1; fi
    if ((rc)); then echo "FAIL: pilot cleaned; root-only evidence: $tmp" >&2; exit "$rc"; fi
    echo "PASS: disposable API stopped and removed; existing services untouched"
    echo "PASS: live standalone cross-CT client pilot; evidence: $tmp"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
pass(){ printf 'PASS: %s\n' "$*"; }

idle_queue(){
    (cd "$installed_dest"; /usr/bin/python3 -B operation_queue.py list) > "$tmp/queue-$1.json"
    /usr/bin/python3 - "$tmp/queue-$1.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
assert d["ok"] and not d["errors"] and not any(r["state"]["status"] in ("queued","running") for r in d["operations"]), "Queue not idle"
PY
}
snapshot(){
    /usr/bin/python3 -B - "$tmp/$1.json" "$node" <<'PY'
import hashlib,json,subprocess,sys
from pathlib import Path
import watcher
d=watcher.observe()
assert d["ok"] and d["mode"]=="standalone" and d["node"]==sys.argv[2]
# Snapshot mount IDs on all matching shares and exact native guest/catalog config bytes.
mounts={}
for row in d["shares"]:
    obs=row["observed"]
    if obs and obs["mount_state"]=="matching":
        mounts[row["id"]]=subprocess.check_output(["findmnt","--noheadings","--mountpoint",obs["mount_point"],"-o","ID,SOURCE,FSTYPE,TARGET"],text=True).strip()
        assert mounts[row["id"]]
assert mounts,"Need at least one existing matching mount to verify preservation"
roots=[Path("/etc/pve/share-manager"),Path("/etc/pve/nodes")/sys.argv[2]/"qemu-server",Path("/etc/pve/nodes")/sys.argv[2]/"lxc"]
files={}
for root in roots:
    if root.exists():
        for p in sorted(root.rglob("*")):
            if p.is_file() and not p.is_symlink():
                files[str(p)]=hashlib.sha256(p.read_bytes()).hexdigest()
services={u:subprocess.check_output(["systemctl","show",u,"-p","ActiveState","-p","InvocationID"],text=True)
          for u in ("pveshare-watcher.service","pveshare-queue-worker.service")}
Path(sys.argv[1]).write_text(json.dumps({"observation":d,"mounts":mounts,"files":files,"services":services},sort_keys=True))
PY
}
idle_queue before

mkdir "$tmp/download" "$tmp/tls"
base="https://raw.githubusercontent.com/Samuel-Ovadya/shares_manager/$commit/v2"
while read -r hash file; do
    curl --proto '=https' --tlsv1.2 -fsSL "$base/$file" -o "$tmp/download/${file##*/}"
    printf '%s  %s\n' "$hash" "$tmp/download/${file##*/}" | sha256sum -c -
done <<'HASHES'
285715cd285478842cc4cec9a752ab39d76cf57c28dc8a1e88b34acc3dc691be  watcher.py
c540e394f46fe768a885be76a2b76be45ea4f62b3809f7a30adf83186a6cd7d1  config_manager.py
96bdeebb75d6af26a7e9191d79595b2b215da91ab33efa23eb2f2cdb34c89935  attachment_manager.py
94cedb013f7e1fae144e94b018b38839b08402cc11680914b27fcf93173fda7f  credential_guard.py
d277366820dd5d930ad81b59fab7ad525528520c33cf15645beb845e3155ce7f  node_api.py
b87d030bcc03c50a2d145800ac1c7b150c4cd23534c3737a223f587c3ac5ba9e  node_api_protocol.py
2ca55ae1dfe5fd729d93ad0cc4b18652bb8be0b4fe6030f4865f4dfe16a953a1  node_api_broker.py
db60427047b0ccb56837bef60f7b6b2f42a96f47c0f119d0bbe65295a71dd319  systemd/pveshare-api-broker.socket
8d7842500a2cc48f9aa57fc626923b24467569f47eed926c62b20d5bceaa8683  systemd/pveshare-api-broker@.service
ac0281a8953155588bdeaa4831d4d89a863bd50046f3862aa29f2e829ac0a22c  systemd/pveshare-api.service
HASHES
/usr/bin/python3 -m compileall -q "$tmp/download"
pass "Pinned code, observer modules and units verified"
# Stage all imports separately, preserving the running manager and its on-disk version.
install -d -o root -g root -m 0755 "$dest"
created_stage=1
for file in watcher.py config_manager.py attachment_manager.py credential_guard.py node_api.py node_api_broker.py node_api_protocol.py; do
    install -o root -g root -m 0644 "$tmp/download/$file" "$dest/$file"
done
cd "$dest"
snapshot before
pass "Existing mounts, guest configs, pmxcfs files and worker/watcher identities captured"

# Generate separate, disposable CAs. Node key and backend key never share an issuer.
(
    cd "$tmp/tls"
    for ca in server-ca backend-client-ca foreign-ca; do
        openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj "/CN=$ca" \
            -addext 'basicConstraints=critical,CA:TRUE' -addext 'keyUsage=critical,keyCertSign,cRLSign' \
            -keyout "$ca.key" -out "$ca.crt" >>"$tmp/openssl.log" 2>&1
    done
    leaf(){
        local name=$1 ca=$2 usage=$3 san=$4
        openssl req -newkey rsa:2048 -nodes -subj "/CN=$name" -keyout "$name.key" -out "$name.csr" >>"$tmp/openssl.log" 2>&1
        printf 'basicConstraints=critical,CA:FALSE\nextendedKeyUsage=%s\nsubjectAltName=%s\n' "$usage" "$san" > ext
        openssl x509 -req -in "$name.csr" -CA "$ca.crt" -CAkey "$ca.key" -CAcreateserial -days 1 -extfile ext -out "$name.crt" >>"$tmp/openssl.log" 2>&1
    }
    leaf node server-ca serverAuth "IP:$bind"
    leaf backend backend-client-ca clientAuth DNS:backend
    leaf foreign foreign-ca clientAuth DNS:foreign
)
port=9443
/usr/bin/python3 - "$bind" "$port" <<'PYBIND'
import socket,sys
with socket.socket() as s: s.bind((sys.argv[1],int(sys.argv[2])))
PYBIND
useradd --system --user-group --no-create-home --shell /usr/sbin/nologin "$account"
created_account=1
install -d -o root -g "$account" -m 0750 "$conf"; created_conf=1
install -d -o root -g "$account" -m 0750 "$conf/tls"
for file in node.key node.crt backend-client-ca.crt; do
    install -o root -g "$account" -m 0640 "$tmp/tls/$file" "$conf/tls/$file"
done
printf 'PVESHARE_API_BIND=%s\nPVESHARE_API_NODE=%s\nPVESHARE_API_PORT=%s\n' "$bind" "$node" "$port" > "$conf/api.conf"
installed=1
for unit in "$api" "$sock" pveshare-api-broker@.service; do
    # The only pilot-specific unit change is the isolated module directory.
    sed 's@/opt/pveshare-watcher/@/opt/pveshare-api-pilot/@g' "$tmp/download/$unit" > "$tmp/download/pilot-$unit"
    install -o root -g root -m 0644 "$tmp/download/pilot-$unit" "$units/$unit"
done
systemd-analyze verify "$units/$api" "$units/$sock" "$units/pveshare-api-broker@.service"
systemctl daemon-reload
started=1
systemctl start "$api"
url="https://$bind:$port/api/v1"
tls=(--noproxy '*' --connect-timeout 3 --max-time 90 --cacert "$tmp/tls/server-ca.crt")
client=(--cert "$tmp/tls/backend.crt" --key "$tmp/tls/backend.key")
get(){ curl -fsS "${tls[@]}" "${client[@]}" "$url/$1" -o "$2"; }
accepted(){ systemctl show "$sock" -p NAccepted --value; }
broker_idle(){
    for _ in {1..100}; do
        [[ $(systemctl show "$sock" -p NConnections --value) == 0 ]] && return
        sleep .1
    done
    echo "Broker did not become idle" >&2; return 1
}
for _ in {1..50}; do
    if get health "$tmp/health.json" 2>/dev/null; then break; fi
    sleep .2
done
[[ -s $tmp/health.json ]]
pid=$(systemctl show "$api" -p MainPID --value)
[[ $pid =~ ^[1-9][0-9]*$ && $(ps -o euid= -p "$pid" | tr -d ' ') == "$(id -u "$account")" ]]
[[ $(stat -c '%U:%G:%a' /run/pveshare-api/observer.sock) == root:pveshare-api:660 ]]
/usr/bin/python3 - "$tmp/health.json" "$node" <<'PY'
import json,sys
d=json.load(open(sys.argv[1])); assert d["ok"] is True and d["node"]==sys.argv[2]
PY
pass "Actual systemd API runs unprivileged; socket permissions correct"
[[ $(accepted) == 0 ]]
sleep 35
get health "$tmp/health-after-idle.json"
[[ $(accepted) == 0 ]]
pass "35s idle plus health requests produced zero broker activations"

deny_tls(){
    if curl -fsS --max-time 8 "$@" >/dev/null 2>>"$tmp/tls-denials.log"; then
        echo "Unexpected TLS success" >&2; return 1
    fi
}
deny_tls "${tls[@]}" "$url/health"
deny_tls "${tls[@]}" --cert "$tmp/tls/foreign.crt" --key "$tmp/tls/foreign.key" "$url/health"
deny_tls --noproxy '*' --cacert "$tmp/tls/foreign-ca.crt" "${client[@]}" "$url/health"
deny_tls "${tls[@]}" "${client[@]}" --resolve "wrong.invalid:$port:$bind" "https://wrong.invalid:$port/api/v1/health"
runuser -u nobody -- /usr/bin/python3 - <<'PY'
import socket
s=socket.socket(socket.AF_UNIX)
try:
    s.connect("/run/pveshare-api/observer.sock")
except PermissionError:
    pass
else:
    raise SystemExit("Unexpected local socket access")
finally:
    s.close()
PY
[[ $(accepted) == 0 ]]
pass "Missing/foreign client, wrong server CA/SAN and unrelated local UID denied without observation"

http_code(){ curl -sS "${tls[@]}" "${client[@]}" -o "$tmp/rejected.json" -w '%{http_code}' "$@"; }
[[ $(http_code -X POST "$url/status") == 405 ]]
[[ $(http_code "$url/status?probe_vms=true") == 400 ]]
[[ $(http_code "$url/operations") == 404 ]]
[[ $(accepted) == 0 ]]
pass "Mutation, VM probe and unknown routes denied without observation"

get node "$tmp/node.json"; broker_idle
[[ $(accepted) == 1 ]]
get cluster "$tmp/cluster.json"; broker_idle
[[ $(accepted) == 2 ]]
get status "$tmp/base.json"; broker_idle
[[ $(accepted) == 3 ]]
get 'status?extended=true' "$tmp/extended.json"; broker_idle
[[ $(accepted) == 4 ]]
/usr/bin/python3 - "$tmp" "$node" <<'PY'
import json,sys,datetime
from pathlib import Path
p=Path(sys.argv[1]); node=sys.argv[2]
def load(n): return json.loads((p/n).read_text())
for name in ("node.json","cluster.json"):
    d=load(name); assert d["ok"] is True and d["read_only"] is True and d["node"]==node
    assert d["mode"]=="standalone" and d["eligible_nodes"]==[node]
base=load("base.json"); ext=load("extended.json")
for d,extended in ((base,False),(ext,True)):
    assert d["ok"] is True and d["read_only"] is True and d["node"]==node
    assert d["mode"]=="standalone" and d["schema_version"]==1
    assert d["probes"]=={"connectivity_requested":extended,"vm_requested":False}
    stamp=datetime.datetime.fromisoformat(d["observed_at"])
    assert -5 <= (datetime.datetime.now(datetime.timezone.utc)-stamp).total_seconds() <= 180
assert base["catalog_fingerprint"]==ext["catalog_fingerprint"]
assert base["attachment_catalog"]["fingerprint"]==ext["attachment_catalog"]["fingerprint"]
PY
pass "Real socket-activated membership, base and extended CLI observations"
# Test from the actual unprivileged Alpine CT, no permanent app or TLS material.
pct exec "$ctid" -- mkdir -m 0755 /opt/pveshare-web/client-pilot
ct_code=1
pct exec "$ctid" -- mkdir -m 0700 /etc/pveshare-web/client-pilot
ct_conf=1
for file in node-client.mjs live-client.mjs; do
    pct push "$ctid" "$here/$file" "/opt/pveshare-web/client-pilot/$file" --perms 0644
done
/usr/bin/python3 - "$tmp/nodes.json" "$node" "$bind" "$port" <<'PYCONFIG'
import json,sys
path,node,host,port=sys.argv[1:]
with open(path,'w') as f: json.dump({"anchor":node,"nodes":[{"node":node,"host":host,"port":int(port)}]},f)
PYCONFIG
pct push "$ctid" "$tmp/nodes.json" /etc/pveshare-web/client-pilot/nodes.json --perms 0600
for file in server-ca.crt backend.crt backend.key; do
    pct push "$ctid" "$tmp/tls/$file" "/etc/pveshare-web/client-pilot/$file" --perms 0600
done
pct exec "$ctid" -- /bin/sh -ec '
    chown root:pveshare-web /etc/pveshare-web/client-pilot /etc/pveshare-web/client-pilot/*
    chmod 0750 /etc/pveshare-web/client-pilot
    chmod 0640 /etc/pveshare-web/client-pilot/*
    test "$(stat -c "%U:%G:%a" /etc/pveshare-web/client-pilot/backend.key)" = root:pveshare-web:640
    su -s /bin/sh -c "node /opt/pveshare-web/client-pilot/live-client.mjs" pveshare-web
'
broker_idle
[[ $(accepted) == 6 ]]
pass "Cross-CT client made exactly two broker activations (base and extended); health/identity checks did not probe"
snapshot after
idle_queue after
/usr/bin/python3 - "$tmp" <<'PY'
import json,sys
from pathlib import Path
p=Path(sys.argv[1])
def load(n): return json.loads((p/n).read_text())
a,b=load("before.json"),load("after.json")
for key in ("mounts","files","services"):
    assert a[key]==b[key], f"State changed during pilot: {key}"
def normalize(d):
    return {k:v for k,v in d.items() if k not in ("observed_at","generated_at")}
assert normalize(a["observation"])==normalize(load("base.json"))==normalize(b["observation"]), "Observation differs from direct CLI evidence or external state drifted"
PY
read -r final_watcher _ < <(sha256sum "$installed_dest/watcher.py")
[[ $final_watcher == "$installed_watcher" ]]
pass "Existing watcher file, mount IDs, guest configurations, pmxcfs files, services and direct observations unchanged"
