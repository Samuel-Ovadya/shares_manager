#!/usr/bin/env bash
# Fresh standalone, or explicitly opted-in clustered installation.
set -Eeuo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
[[ $EUID == 0 && -t 0 ]] || { echo 'Run interactively as root on Proxmox.'; exit 1; }
sha256sum -c deploy/SHA256SUMS
source deploy/unit-preflight.sh
command -v pct
mode=standalone
node_only=0
case "${1:-}" in
  '') ;;
  --clustered) mode=clustered ;;
  --clustered-node) mode=clustered; node_only=1 ;;
  *) echo 'Usage: install.sh [--clustered | --clustered-node]'; exit 2 ;;
esac
[[ $# -le 1 ]]
if [[ $mode == standalone ]]; then
  node=$(cd v2; /usr/bin/python3 -B -c 'import config_manager as c; print(c.check_standalone())')
else
  node=$(cd v2; /usr/bin/python3 -B -c 'import cluster_catalog as c; s=c.scope(); assert s.mode=="clustered"; print(s.node)')
fi
echo "Verified $mode node: $node"
units=(pveshare-api.service pveshare-api-broker.socket pveshare-api-broker@.service pveshare-write-broker.socket pveshare-write-broker@.service pveshare-guest-reader.socket pveshare-guest-reader@.service pveshare-queue-worker.service)
die(){ echo "$*" >&2; exit 1; }
for p in /opt/pveshare-api /opt/pveshare-watcher /etc/pveshare-api /etc/share_manager /usr/local/sbin/pveshare /run/pveshare-api; do
  [[ ! -e $p && ! -L $p ]] || die "Existing installation path: $p"
done
if [[ $node_only == 0 ]]; then
  [[ ! -e /etc/pve/share-manager && ! -L /etc/pve/share-manager ]] || die 'Existing shared catalog; first-node install requires a clean catalog'
else
  [[ -d /etc/pve/share-manager && ! -L /etc/pve/share-manager ]] || die 'Existing shared catalog required on additional node'
  for d in shares attachments attachment-definitions operations; do
    [[ -d /etc/pve/share-manager/$d && ! -L /etc/pve/share-manager/$d ]] || die 'Shared catalog incomplete'
  done
fi
for unit in "${units[@]}" pveshare-watcher.service; do
  absent_unit "$unit" || die "Existing or uninspectable unit: $unit"
  [[ ! -e /etc/systemd/system/$unit.d && ! -L /etc/systemd/system/$unit.d ]] || die "Existing unit override: $unit"
done
! getent passwd pveshare-api >/dev/null || die 'Existing API account'
! getent group pveshare-api >/dev/null || die 'Existing API group'
if ! command -v mount.cifs >/dev/null || ! /usr/bin/python3 -E -s -c 'import uvicorn,h11'; then
  echo 'Missing host dependencies. Install signed Debian/Proxmox packages (no unrelated upgrade).'
  read -rp 'Type PACKAGES to install cifs-utils, python3-uvicorn, python3-h11: ' packages
  [[ $packages == PACKAGES ]] || die 'Missing dependencies; cancelled.'
  apt-get update
  apt-get install --no-install-recommends cifs-utils python3-uvicorn python3-h11
fi
command -v mount.cifs >/dev/null
/usr/bin/python3 -E -s -c 'import uvicorn,h11'
if [[ $node_only == 0 ]]; then
read -rp 'Create a new WebApp CT now? [Y/n]: ' create
case "$create" in ''|y|Y) bash webapp/install-webapp-lxc.sh;; n|N) ;; *) die 'Invalid selection';; esac
read -rp 'Bootstrapped WebApp CTID: ' ct
bash webapp/install-webapp-lxc.sh --verify "$ct"
fi
read -rp 'Proxmox management IPv4: ' host
read -rp 'WebApp CT IPv4: ' client
if [[ $node_only == 0 ]]; then
read -rp 'Browser HTTPS origins (comma-separated exact URLs, e.g. https://shares.example.internal,https://shares.example.internal:444): ' origins
else
origins="http://$client:8080"
fi
endpoint=
ranges=--flexible
if [[ $node_only == 0 ]]; then
  read -rp 'HTTPS machine origin (Traefik route to CT port 8081): ' endpoint
  read -rp 'Allowed node management CIDRs (comma-separated, or --flexible): ' ranges
  ranges=${ranges:---flexible}
fi
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
/usr/bin/python3 - "$host" "$client" "$node" "$origins" "$tmp" "$mode" "$endpoint" "$ranges" "$node_only" <<'PY'
import ipaddress,json,sys,urllib.parse
host,client,node,origins,out,mode,endpoint,ranges,node_only=sys.argv[1:]
from pathlib import Path
out=Path(out)
a,b=map(ipaddress.IPv4Address,(host,client))
assert a!=b
assert all(any(x in ipaddress.ip_network(n) for n in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16')) for x in (a,b))
origins=[x.strip() for x in origins.split(',')]
assert 1<=len(origins)<=8 and len(set(origins))==len(origins)
for origin in origins:
    o=urllib.parse.urlsplit(origin)
    assert (o.scheme == 'https' or (node_only == '1' and o.scheme == 'http')) and o.hostname and not o.username and not o.password and not o.path and not o.query and not o.fragment
    assert o.port is None or (1<=o.port<=65535 and o.port!=(443 if o.scheme=='https' else 80))
    assert origin==o.scheme+'://'+o.netloc and o.netloc==o.netloc.lower() and not any(c.isspace() for c in origin) and '*' not in origin

cfg={'transport':'paired-https','nodes':[{'node':node,'host':host,'port':9080}], 'anchor':node,'enable_writes':True,'write_origins':origins}
if mode=='clustered':
    cfg.update(enable_cluster_catalog=True, enable_cluster_effects=True)
(out/'nodes.json').write_text(json.dumps(cfg)+"\n")
if node_only=='0':
    u=urllib.parse.urlsplit(endpoint)
    assert u.scheme=="https" and u.hostname and u.username is None and u.password is None and endpoint=="https://"+u.netloc and u.netloc==u.netloc.lower() and u.port!=443 and not any(c.isspace() for c in endpoint)
    assert u.port is None or 1<=u.port<=65535
    nets=[] if ranges=="--flexible" else [ipaddress.IPv4Network(x.strip(),strict=True) for x in ranges.split(",")]
    private=[ipaddress.IPv4Network(n) for n in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")]
    assert len(nets)<=8 and all(n.prefixlen>=16 and any(n.subnet_of(p) for p in private) for n in nets)
    assert not nets or any(a in n for n in nets), "Policy must include the first node"
    (out/'node-enrollment.json').write_text(json.dumps({"schema_version":1,"endpoint":endpoint,"allowed_cidrs":[str(n) for n in nets]})+"\n")
    (out/'guest-agent.json').write_text(json.dumps({"enabled":True,"endpoint":endpoint})+"\n")
PY
ip -4 addr show | grep -F "inet $host/" >/dev/null
if [[ $node_only == 0 ]]; then
pct exec "$ct" -- ip -4 addr show | grep -F "inet $client/" >/dev/null
pct exec "$ct" -- sh -ec 'for p in /opt/pveshare-web/dashboard /etc/pveshare-web/nodes.json /etc/init.d/pveshare-web /etc/conf.d/pveshare-web /etc/pveshare-web/node-trust.json /etc/pveshare-web/node-enrollment.json /etc/pveshare-web/guest-agent.json /etc/pveshare-web/admin-auth.enabled /var/lib/pveshare-web/admin-password.json /var/lib/pveshare-web/paired-registered-nodes.json /var/lib/pveshare-web/guest-agents.json; do test ! -e "$p" && test ! -L "$p"; done'
fi
if [[ $mode == clustered ]]; then
  echo 'Experimental cluster runtime: every participating node must use this release and native queue. No concurrent manual guest/mount/migration changes. Review the documented validation limits first.'
fi
echo 'Confirm firewall access: only the WebApp CT may reach node TCP 9080. Management uses pinned HTTPS; route browser HTTPS to CT 8080 and machine HTTPS to CT 8081.'
echo 'Direct CT HTTP must be restricted to the trusted proxy; use the configured HTTPS browser origins.' 
read -rp 'Type INSTALL to install fresh services with writes enabled: ' answer
[[ $answer == INSTALL ]] || die 'Cancelled'
if [[ $node_only == 0 ]]; then
  python3 -I - "$tmp/password.json" <<'PY'
import getpass, hashlib, json, pathlib, secrets, sys
p=getpass.getpass("New WebApp administrator password: ")
q=getpass.getpass("Confirm password: ")
if p!=q or not 12<=len(p.encode("utf-8"))<=256 or "\0" in p:
    raise SystemExit("Passwords must match and contain 12 to 256 UTF-8 bytes.")
salt=secrets.token_bytes(16)
key=hashlib.pbkdf2_hmac("sha256",p.encode("utf-8"),salt,600000,dklen=32)
pathlib.Path(sys.argv[1]).write_text(json.dumps({"schema_version":2,"salt":salt.hex(),"hash":key.hex()})+"\n")
PY
  printf '1\n' > "$tmp/admin-auth.enabled"
fi
trap 'echo "Install interrupted. Run deploy/cleanup.sh for inventory; no automatic destructive rollback." >&2' ERR
# Canonical mount parent is required by the guarded registration preflight.
# Never chmod or replace an existing directory or mount.
if [[ ! -e /mnt/nas && ! -L /mnt/nas ]]; then install -d -m 0755 /mnt/nas; fi
[[ -d /mnt/nas && ! -L /mnt/nas && $(stat -c %u /mnt/nas) == 0 ]] || die 'Unsafe canonical mount parent'
install -d -m 0755 /opt/pveshare-api
install -d -m 0700 /etc/share_manager /etc/share_manager/shares /etc/share_manager/credentials /etc/pveshare-api
# Root broker approval attestation; never copy this key into the WebApp.
python3 -I - <<'PYKEY'
import os
with open("/etc/pveshare-api/queue-approval.key", "xb") as f:
    f.write(os.urandom(32))
PYKEY
if [[ $node_only == 0 ]]; then
  mkdir -p /etc/pve/share-manager/{shares,attachments,attachment-definitions,operations}
fi
install -m 0755 v2/pve_share_manager.sh /opt/pveshare-api/pve_share_manager.sh
ln -s /opt/pveshare-api/pve_share_manager.sh /usr/local/sbin/pveshare
for src in v2/*.py; do
  [[ ${src##*/} == test_* ]] || install -m 0644 "$src" /opt/pveshare-api/
done
install -m 0644 v2/cluster_lock.pl /opt/pveshare-api/cluster_lock.pl
useradd --system --user-group --no-create-home --shell /usr/sbin/nologin pveshare-api
printf 'PVESHARE_API_BIND=%s\nPVESHARE_API_NODE=%s\nPVESHARE_API_PORT=9080\nPVESHARE_API_CLIENT=%s\n' "$host" "$node" "$client" > /etc/pveshare-api/api.conf
for unit in "${units[@]}"; do
  case "$unit" in
    pveshare-api.service)
      sed 's@/opt/pveshare-watcher/node_api.py @/opt/pveshare-api/node_api_http.py @;s@--port ${PVESHARE_API_PORT}@--port ${PVESHARE_API_PORT} --client-ip ${PVESHARE_API_CLIENT} --enable-writes@;s@Requires=pveshare-api-broker.socket@Requires=pveshare-api-broker.socket pveshare-write-broker.socket@;s@authenticated node read API@private HTTP node API@' "v2/systemd/$unit" > "$tmp/$unit";;
    pveshare-queue-worker.service)
      cat > "$tmp/$unit" <<'UNIT'
[Unit]
Description=PVE Share Manager standalone queue worker
After=pve-cluster.service
[Service]
Type=simple
ExecStart=/usr/bin/python3 -E -s -B /opt/pveshare-api/queue_worker.py run
User=root
UMask=0077
Restart=on-failure
RestartSec=5
[Install]
WantedBy=multi-user.target
UNIT
      ;;
    *) sed 's@/opt/pveshare-watcher/@/opt/pveshare-api/@g' "v2/systemd/$unit" > "$tmp/$unit";;
  esac
  install -m 0644 "$tmp/$unit" "/etc/systemd/system/$unit"
done
if [[ $mode == clustered ]]; then
  /usr/bin/python3 -B /opt/pveshare-api/cluster_transaction.py --check
  install -d -m 0755 /etc/systemd/system/pveshare-write-broker@.service.d
  printf '[Service]\nEnvironment=PVESHARE_CLUSTER_CATALOG=1 PVESHARE_CLUSTER_EFFECTS=1\n' > /etc/systemd/system/pveshare-write-broker@.service.d/cluster.conf
  sed -i 's@queue_worker.py run@cluster_preview_worker.py run --effects@;s@standalone queue worker@cluster queue worker@' /etc/systemd/system/pveshare-queue-worker.service
fi
# Generate node identity before starting any listener. No legacy HTTP window.
pair_output=$(bash deploy/paired-node-transport.sh prepare-node)
pair_file=$(sed -n 's/^Private pairing export: //p' <<<"$pair_output")
[[ $pair_file =~ ^/root/pveshare-node-pair\.[A-Za-z0-9]+$ && -f $pair_file && ! -L $pair_file && $(stat -c '%u:%a' "$pair_file") == 0:600 ]] || die 'Invalid pairing export'
echo "Private pairing export: $pair_file"
install -d -m 0755 /etc/systemd/system/pveshare-api.service.d
cat > /etc/systemd/system/pveshare-api.service.d/paired.conf <<'UNIT'
[Service]
ExecStart=
ExecStart=/usr/bin/python3 -E -s -B /opt/pveshare-api/node_api_http.py --bind ${PVESHARE_API_BIND} --node ${PVESHARE_API_NODE} --port ${PVESHARE_API_PORT} --identity-dir ${CREDENTIALS_DIRECTORY} --enable-writes
LoadCredential=node.crt:/etc/pveshare-api/paired/node.crt
LoadCredential=node.key:/etc/pveshare-api/paired/node.key
LoadCredential=token.sha256:/etc/pveshare-api/paired/token.sha256
UNIT
chmod 644 /etc/systemd/system/pveshare-api.service.d/paired.conf
if [[ $node_only == 0 ]]; then
  python3 -I - "$pair_file" "$tmp/node-trust.json" "$node" <<'PY'
import json,sys,pathlib
a=json.loads(pathlib.Path(sys.argv[1]).read_text())
assert a["node"]==sys.argv[3]
pathlib.Path(sys.argv[2]).write_text(json.dumps({"schema_version":1,"nodes":{a["node"]:{"certificate":a["certificate"],"token":a["token"]}}})+"\n")
PY
fi
systemctl daemon-reload
systemctl enable --now pveshare-api-broker.socket pveshare-write-broker.socket pveshare-guest-reader.socket pveshare-queue-worker.service pveshare-api.service
if [[ $node_only == 0 ]]; then
# The parent umask is 077; root-owned application directories must be
# traversable by the dedicated unprivileged WebApp account.
pct exec "$ct" -- mkdir -m 0755 /opt/pveshare-web/dashboard
pct exec "$ct" -- mkdir -m 0755 /opt/pveshare-web/dashboard/public
for f in server.mjs node-client.mjs node-registry.mjs write-client.mjs guest-agents.mjs paired-registry.mjs public/index.html public/app.js public/style.css; do
  pct push "$ct" "webapp/$f" "/opt/pveshare-web/dashboard/$f" --perms 0644
done
bash deploy/build-guest-agent-bundle.sh "$tmp/guest-agent.tar.gz"
pct push "$ct" "$tmp/guest-agent.tar.gz" /opt/pveshare-web/dashboard/guest-agent.tar.gz --perms 0644
pct push "$ct" webapp/pveshare-web.openrc /etc/init.d/pveshare-web --perms 0755
printf 'PVESHARE_WEB_BIND=0.0.0.0\nPVESHARE_WEB_PORT=8080\n' > "$tmp/web.conf"
pct push "$ct" "$tmp/web.conf" /etc/conf.d/pveshare-web --perms 0644
for f in nodes.json node-trust.json node-enrollment.json guest-agent.json; do
  pct push "$ct" "$tmp/$f" "/etc/pveshare-web/$f" --perms 0640
  pct exec "$ct" -- chown root:pveshare-web "/etc/pveshare-web/$f"
done
pct push "$ct" "$tmp/admin-auth.enabled" /etc/pveshare-web/admin-auth.enabled --perms 0644
pct push "$ct" "$tmp/password.json" /var/lib/pveshare-web/admin-password.json --perms 0600
pct exec "$ct" -- sh -ec 'chown pveshare-web:pveshare-web /var/lib/pveshare-web/admin-password.json; chown -R root:root /opt/pveshare-web/dashboard; rc-update add pveshare-web default; rc-service pveshare-web start'
echo "Installed $mode paired node and password-protected WebApp CT=$ct."
echo 'Verify browser login over Traefik HTTPS and node status manually. No smoke or enrollment requests were sent.'
echo 'Keep the pairing export private; remove it when recovery is no longer required.'
else
  echo "Installed paired clustered node $node. No second WebApp was created."
  echo 'Create an invitation in the existing WebUI, then run bash deploy/enroll-paired-node.sh HTTPS_MACHINE_ORIGIN on this node.'
fi
