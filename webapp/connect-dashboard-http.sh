#!/usr/bin/env bash
# Install persistent private HTTP node API plus dashboard source; existing watcher/worker remain active.
set -Eeuo pipefail
umask 077
[[ $EUID == 0 && -t 0 && $# == 3 ]] || { echo "Usage (interactive root): bash connect-dashboard-http.sh CTID NODE_MANAGEMENT_IPV4 WEBAPP_IPV4"; exit 1; }
ctid=$1
bind=$2
client=$3
[[ $ctid =~ ^[1-9][0-9]{1,8}$ ]]
/usr/bin/python3 - "$bind" "$client" <<'PYIP'
import ipaddress,sys
a,b=map(ipaddress.IPv4Address,sys.argv[1:]); assert a!=b
assert all(x.is_private and not (x.is_loopback or x.is_unspecified or x.is_multicast or x.is_link_local) for x in (a,b))
PYIP
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
cd "$here"
sha256sum -c SHA256SUMS
bash "$here/install-webapp-lxc.sh" --verify "$ctid"
# An installed dashboard is required; no replacement of unknown application code.
pct exec "$ctid" -- rc-service pveshare-web status
pct exec "$ctid" -- /bin/sh -ec '
    test -f /opt/pveshare-web/dashboard/server.mjs
    test ! -L /opt/pveshare-web/dashboard
    test ! -e /etc/pveshare-web/nodes.json && test ! -L /etc/pveshare-web/nodes.json
    test ! -e /etc/pveshare-web/tls && test ! -L /etc/pveshare-web/tls
    test ! -e /opt/pveshare-web/dashboard/.live-http-check.mjs && test ! -L /opt/pveshare-web/dashboard/.live-http-check.mjs
'
pct exec "$ctid" -- ip -4 addr show | grep -F "inet $client/" >/dev/null
commit=3548a3a316cb99de44ebdb4469c8c345865e1969
installed_dest=/opt/pveshare-watcher
dest=/opt/pveshare-api
conf=/etc/pveshare-api
units=/etc/systemd/system
api=pveshare-api.service
sock=pveshare-api-broker.socket
account=pveshare-api
[[ -d $installed_dest && ! -L $installed_dest ]]
for command in curl systemctl systemd-analyze /usr/bin/python3 sha256sum runuser useradd userdel groupdel getent findmnt dpkg-query ps; do
    command -v "$command" >/dev/null || { echo "Missing prerequisite: $command"; exit 1; }
done
# Never overwrite a prior installation, unit override, socket, or account.
for p in "$conf" "$dest" "$installed_dest"/node_api{,_broker,_protocol}.py \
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
port=9080
echo "Standalone node: $node. Private plain HTTP API on $bind:$port, accepted TCP source $client, CT $ctid."
echo "No encryption or application credentials on this link. Use an isolated network and deny other remote sources."
echo "Existing watcher/worker stay running. No mounts, credentials, guests, catalog or queue changes."
echo "Verify the installed distro package security status (including h11) before proceeding."
echo "Before proceeding, confirm existing firewall policy allows $client to reach $bind:$port and denies other remote sources. No firewall/network changes are made."
read -rp 'Close dashboard tabs; no concurrent admin/guest changes/queue requests; packages and firewall reviewed. Type CONNECT: ' confirm
[[ $confirm == CONNECT ]]
tmp=$(mktemp -d /root/pveshare-http-install.XXXXXX)
created_account=0 created_conf=0 created_stage=0 installed=0 started=0 enabled=0 ct_changed=0 success=0
cleanup(){
    local rc=$? cleanup_failed=0
    trap - EXIT
    set +e
    if ((success)); then
        echo "PASS: persistent private HTTP node source connected; root evidence: $tmp"
        exit "$rc"
    fi
    if ((ct_changed)); then
        pct exec "$ctid" -- rc-service pveshare-web stop || cleanup_failed=1
        pct exec "$ctid" -- rm -f /etc/pveshare-web/nodes.json /opt/pveshare-web/dashboard/.live-http-check.mjs || cleanup_failed=1
        for file in server.mjs node-client.mjs; do
            pct push "$ctid" "$tmp/old-$file" "/opt/pveshare-web/dashboard/$file" --perms 0644 || cleanup_failed=1
        done
        pct exec "$ctid" -- rc-service pveshare-web start || cleanup_failed=1
    fi
    if ((enabled)); then systemctl disable "$api" || cleanup_failed=1; fi
    if ((started)); then
        systemctl stop "$api" "$sock" || cleanup_failed=1
        systemctl stop 'pveshare-api-broker@*.service' 2>/dev/null || true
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
    if ((cleanup_failed)); then echo "FAIL: cleanup requires inspection: $tmp" >&2; exit 1; fi
    echo "FAIL: restored prior WebApp and removed new API, root evidence: $tmp" >&2
    exit 1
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

mkdir "$tmp/download"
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

# Retain the existing dashboard source for rollback. Do not overwrite arbitrary versions.
for f in server.mjs node-client.mjs; do
    pct pull "$ctid" "/opt/pveshare-web/dashboard/$f" "$tmp/old-$f"
done
echo 'Validating prior dashboard source hashes'
(cd "$tmp"; sha256sum -c - <<'OLD'
ad0d41c6c68d65b1b25ace357292d1ab3d79b75e6dbfcdbf12cfecd2e0c19b00  old-server.mjs
7bb826a1db7ae73300a7174f9adbadf3cdd3adf81f9f246a5ea98adb36ad1937  old-node-client.mjs
OLD
) || (cd "$tmp"; sha256sum -c - <<'NEW'
0484d7ee08715254677594399277102565aae277f27463bbf3ddce45af3600ac  old-server.mjs
e7e8bcdce64696781f8800a5b4be3d0f568f0417a14b7b4810c23be231c22df2  old-node-client.mjs
NEW
)
# A leftover empty runtime directory from a stopped pilot is safe to remove; never rm -rf it.
if [[ -e /run/pveshare-api || -L /run/pveshare-api ]]; then
    [[ -d /run/pveshare-api && ! -L /run/pveshare-api ]]
    rmdir /run/pveshare-api
fi
/usr/bin/python3 - "$bind" "$port" <<'PYBIND'
import socket,sys
with socket.socket() as s: s.bind((sys.argv[1],int(sys.argv[2])))
PYBIND
install -o root -g root -m 0644 "$here/node_api_http.py" "$dest/node_api_http.py"
useradd --system --user-group --no-create-home --shell /usr/sbin/nologin "$account"
created_account=1
install -d -o root -g "$account" -m 0750 "$conf"; created_conf=1
printf 'PVESHARE_API_BIND=%s\nPVESHARE_API_NODE=%s\nPVESHARE_API_PORT=%s\nPVESHARE_API_CLIENT=%s\n' "$bind" "$node" "$port" "$client" > "$conf/api.conf"
installed=1
for unit in "$api" "$sock" pveshare-api-broker@.service; do
    sed 's@/opt/pveshare-watcher/@/opt/pveshare-api/@g' "$tmp/download/$unit" > "$tmp/download/private-$unit"
    if [[ $unit == "$api" ]]; then
        sed -i 's@/node_api.py @/node_api_http.py @;s@--port \${PVESHARE_API_PORT}@--port \${PVESHARE_API_PORT} --client-ip \${PVESHARE_API_CLIENT}@;s@authenticated node read API@private HTTP node read API@' "$tmp/download/private-$unit"
    fi
    install -o root -g root -m 0644 "$tmp/download/private-$unit" "$units/$unit"
done
systemd-analyze verify "$units/$api" "$units/$sock" "$units/pveshare-api-broker@.service"
systemctl daemon-reload
started=1
systemctl start "$api"
# The host itself is not the allowed TCP peer. A spoofed forwarded header must fail.
for _ in {1..30}; do
    code=$(curl --noproxy '*' --max-time 2 -s -o /dev/null -w '%{http_code}' -H "X-Forwarded-For: $client" "http://$bind:$port/api/v1/health" || true)
    [[ $code == 403 ]] && break
    sleep .2
done
[[ $code == 403 ]]
[[ $(systemctl show "$sock" -p NAccepted --value) == 0 ]]
pass "Host peer and spoofed forwarded header denied without broker activation"
# Update only the existing dashboard transport and config.
ct_changed=1
pct exec "$ctid" -- rc-service pveshare-web stop
for f in server.mjs node-client.mjs; do
    pct push "$ctid" "$here/$f" "/opt/pveshare-web/dashboard/$f" --perms 0644
done
/usr/bin/python3 - "$tmp/nodes.json" "$node" "$bind" "$port" <<'PYCONFIG'
import json,sys
path,node,host,port=sys.argv[1:]
with open(path,'w') as f: json.dump({"transport":"http","anchor":node,"nodes":[{"node":node,"host":host,"port":int(port)}]},f)
PYCONFIG
pct push "$ctid" "$tmp/nodes.json" /etc/pveshare-web/nodes.json --perms 0644
pct exec "$ctid" -- rc-service pveshare-web start
# Run the real dashboard check as the service account; remove the temporary check afterwards.
pct push "$ctid" "$here/live-dashboard-check.mjs" /opt/pveshare-web/dashboard/.live-http-check.mjs --perms 0644
for _ in {1..30}; do
    if pct exec "$ctid" -- node -e 'fetch("http://127.0.0.1:8080/api/v1/health").then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))'; then break; fi
    sleep .3
done
pct exec "$ctid" -- su -s /bin/sh -c 'node /opt/pveshare-web/dashboard/.live-http-check.mjs' pveshare-web
pct exec "$ctid" -- rm -f /opt/pveshare-web/dashboard/.live-http-check.mjs
[[ $(systemctl show "$sock" -p NAccepted --value) == 2 ]]
pass "Dashboard health/static/mutation checks produced no probes; base and extended produced two"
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
assert normalize(a["observation"])==normalize(b["observation"]), "Direct CLI evidence changed"
PY
read -r final_watcher _ < <(sha256sum "$installed_dest/watcher.py")
[[ $final_watcher == "$installed_watcher" ]]
pass "Existing watcher file, mount IDs, guest configurations, pmxcfs files, services and direct observations unchanged"

systemctl enable "$api"
enabled=1
success=1
