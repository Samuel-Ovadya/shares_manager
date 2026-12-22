#!/usr/bin/env bash
# One-node development pilot against the previously installed HTTP read-only stack.
# Preserve existing guest configs, mount and catalog; no cleanup or guest start.
set -Eeuo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
[[ $EUID == 0 && -t 0 && $# == 1 && $1 =~ ^[1-9][0-9]{2,8}$ ]] || { echo 'Usage: stage-existing.sh WEBAPP_CTID'; exit 2; }
ct=$1
die(){ echo "$*" >&2; exit 1; }
sha256sum -c deploy/SHA256SUMS
source deploy/unit-preflight.sh
node=$(cd v2; python3 -B -c 'import config_manager as c; print(c.check_standalone())')
bash webapp/install-webapp-lxc.sh --verify "$ct"
# Scope this development upgrade to the known prior layout. Never change
# the legacy CLI's resolved path: live startup units refer to that path.
[[ -L /usr/local/sbin/pveshare && $(readlink -f /usr/local/sbin/pveshare) == /root/pve_share_manager.sh ]] || die 'Unexpected prior CLI path'
[[ -f /root/pve_share_manager.sh && ! -L /root/pve_share_manager.sh ]] || die 'Unexpected legacy CLI'
[[ -d /opt/pveshare-api && ! -L /opt/pveshare-api ]] || die 'Expected prior API directory'
[[ -d /opt/pveshare-watcher && ! -L /opt/pveshare-watcher ]] || die 'Expected prior watcher directory'
for unit in pveshare-api.service pveshare-api-broker.socket pveshare-queue-worker.service pveshare-watcher.service; do
  systemctl is-active --quiet "$unit" || die "Expected active prior service: $unit"
done
for unit in pveshare-write-broker.socket pveshare-write-broker@.service; do
  absent_unit "$unit" || die "Unexpected existing or uninspectable write unit: $unit"
done
[[ ! -e /run/pveshare-api/write.sock && ! -L /run/pveshare-api/write.sock ]] || die 'Existing write socket'
for unit in pveshare-api.service pveshare-api-broker.socket pveshare-api-broker@.service pveshare-queue-worker.service pveshare-write-broker.socket pveshare-write-broker@.service; do
  [[ ! -e /etc/systemd/system/$unit.d && ! -L /etc/systemd/system/$unit.d ]] || die "Unexpected unit override: $unit"
done
getent passwd pveshare-api >/dev/null && getent group pveshare-api >/dev/null
# Read only the fixed configuration fields, never source a shell config.
read -r host client port < <(python3 - /etc/pveshare-api/api.conf "$node" <<'PY'
import ipaddress,sys
from pathlib import Path
cfg={}
for line in Path(sys.argv[1]).read_text().splitlines():
    if not line.strip() or line.lstrip().startswith('#'): continue
    k,v=line.split('=',1)
    assert k not in cfg
    cfg[k]=v
assert cfg['PVESHARE_API_NODE']==sys.argv[2]
a,b=map(ipaddress.IPv4Address,(cfg['PVESHARE_API_BIND'],cfg['PVESHARE_API_CLIENT']))
assert a!=b and all(any(x in ipaddress.ip_network(n) for n in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16')) for x in (a,b))
p=int(cfg['PVESHARE_API_PORT'])
assert 1024<=p<=65535
print(a,b,p)
PY
)
ip -4 addr show | grep -F "inet $host/" >/dev/null
pct exec "$ct" -- ip -4 addr show | grep -F "inet $client/" >/dev/null
pct exec "$ct" -- sh -ec 'test -f /opt/pveshare-web/dashboard/server.mjs; test -f /etc/pveshare-web/nodes.json; test -f /etc/conf.d/pveshare-web; test -f /etc/init.d/pveshare-web'
# Validate all historical records against the new queue schema before stopping
# anything. No record rewrite or migration.
(cd v2; python3 -B - <<'PY'
import config_manager as cm
import operation_queue as q
import startup_apply
startup_apply.verify_cli()
node=cm.check_standalone()
with cm.local_writer_lock(q.LOCK):
    store=q.Store(q.DIRECTORY,node,cm.check_standalone,lambda:cm.list_definitions(cm.DEFAULT_DIRECTORY))
    result=store.list()
    assert not result['errors'],result['errors']
    assert all(r['state']['status'] not in ('queued','running','uncertain') for r in result['operations'])
    print('PASS: compatible CLI and terminal historical queue',len(result['operations']))
PY
)
read -rp "Browser origin [http://$client:8080]: " origin
origin=${origin:-http://$client:8080}
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
python3 - "$host" "$node" "$port" "$origin" "$tmp/nodes.json" <<'PY'
import json,sys,urllib.parse
host,node,port,origin,out=sys.argv[1:]
u=urllib.parse.urlsplit(origin)
assert u.scheme in ('http','https') and u.hostname and not u.username and not u.password and not u.path and not u.query and not u.fragment
with open(out,'w') as f:
    json.dump({'transport':'http','nodes':[{'node':node,'host':host,'port':int(port)}],
               'anchor':node,'enable_writes':True,'write_origin':origin},f)
PY
echo "Stage HTTP writes on $host:$port and CT $ct ($client). Browser origin $origin"
echo 'Keep existing SMB share and guest configuration unchanged. Only project services/CLI/WebApp files will change.'
echo 'Verify firewall: API reachable only from WebApp CT, WebApp only from trusted admin/Traefik. No concurrent admin or queue requests.'
read -rp 'Type STAGE to back up and stage this existing pilot: ' confirm
[[ $confirm == STAGE ]] || exit 1
backup=$(mktemp -d /root/pveshare-stage.XXXXXX)
echo "Root-only backup: $backup"
trap 'echo "Stage interrupted. Inspect services; backup $backup. No automatic rollback of live data." >&2' ERR
tar --numeric-owner -C / -cf "$backup/host.tar"   opt/pveshare-api opt/pveshare-watcher etc/pveshare-api root/pve_share_manager.sh   usr/local/sbin/pveshare etc/systemd/system/pveshare-api.service   etc/systemd/system/pveshare-api-broker.socket etc/systemd/system/pveshare-api-broker@.service   etc/systemd/system/pveshare-queue-worker.service etc/systemd/system/pveshare-watcher.service
tar -tf "$backup/host.tar" >/dev/null
pct exec "$ct" -- tar -C / -cf - opt/pveshare-web/dashboard etc/pveshare-web/nodes.json etc/init.d/pveshare-web etc/conf.d/pveshare-web > "$backup/webapp.tar"
tar -tf "$backup/webapp.tar" >/dev/null
# Capture immutable identities of all shared artifacts and guests (no credential contents).
find /etc/pve/nodes -type f -name '*.conf' -print0 | sort -z | xargs -0 -r sha256sum > "$backup/guest-before.sha"
find /etc/pve/share-manager /etc/share_manager -type f -print0 | sort -z | xargs -0 -r sha256sum > "$backup/catalog-before.sha"
findmnt -rn -o TARGET,SOURCE,FSTYPE | awk '$1=="/mnt/nas" || index($1,"/mnt/nas/")==1' > "$backup/mount-before"
pct exec "$ct" -- rc-service pveshare-web stop
systemctl stop pveshare-api.service pveshare-api-broker.socket pveshare-queue-worker.service pveshare-watcher.service
if systemctl list-units --state=running --no-legend 'pveshare-api-broker@*' | grep -q .; then die 'Observer instance still running'; fi
# Keep same resolved CLI path for legacy share startup unit identities.
install -m 0755 v2/pve_share_manager.sh /root/pve_share_manager.sh
for src in v2/*.py; do [[ ${src##*/} == test_* ]] || install -m 0644 "$src" /opt/pveshare-api/; done
install -m 0644 v2/cluster_lock.pl /opt/pveshare-api/cluster_lock.pl
for unit in pveshare-api-broker.socket pveshare-api-broker@.service pveshare-write-broker.socket pveshare-write-broker@.service; do
  sed 's@/opt/pveshare-watcher/@/opt/pveshare-api/@g' "v2/systemd/$unit" > "$tmp/$unit"
  install -m 0644 "$tmp/$unit" "/etc/systemd/system/$unit"
done
sed 's@/opt/pveshare-watcher/node_api.py @/opt/pveshare-api/node_api_http.py @;s@--port ${PVESHARE_API_PORT}@--port ${PVESHARE_API_PORT} --client-ip ${PVESHARE_API_CLIENT} --enable-writes@;s@Requires=pveshare-api-broker.socket@Requires=pveshare-api-broker.socket pveshare-write-broker.socket@;s@authenticated node read API@private HTTP node API@' v2/systemd/pveshare-api.service > "$tmp/api.service"
install -m 0644 "$tmp/api.service" /etc/systemd/system/pveshare-api.service
cat > "$tmp/worker.service" <<'UNIT'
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
install -m 0644 "$tmp/worker.service" /etc/systemd/system/pveshare-queue-worker.service
# Leave old periodic watcher stopped, not deleted; the new API observes on demand.
systemctl daemon-reload
systemctl start pveshare-api-broker.socket pveshare-write-broker.socket pveshare-queue-worker.service pveshare-api.service
for f in server.mjs node-client.mjs node-registry.mjs write-client.mjs public/index.html public/app.js public/style.css; do
  pct push "$ct" "webapp/$f" "/opt/pveshare-web/dashboard/$f" --perms 0644
done
pct push "$ct" "$tmp/nodes.json" /etc/pveshare-web/nodes.json --perms 0644
pct push "$ct" webapp/pveshare-web.openrc /etc/init.d/pveshare-web --perms 0755
printf 'PVESHARE_WEB_BIND=0.0.0.0\nPVESHARE_WEB_PORT=8080\n' > "$tmp/web.conf"
pct push "$ct" "$tmp/web.conf" /etc/conf.d/pveshare-web --perms 0644
pct exec "$ct" -- sh -ec 'chown -R root:root /opt/pveshare-web/dashboard; chown root:pveshare-web /etc/pveshare-web/nodes.json; chmod 640 /etc/pveshare-web/nodes.json; rc-service pveshare-web start'
bash deploy/smoke.sh "$ct" "$node" "$origin"
sha256sum -c "$backup/guest-before.sha" >/dev/null
sha256sum -c "$backup/catalog-before.sha" >/dev/null
findmnt -rn -o TARGET,SOURCE,FSTYPE | awk '$1=="/mnt/nas" || index($1,"/mnt/nas/")==1' | cmp - "$backup/mount-before"
printf 'PASS: existing deployment staged; guest/catalog hashes and mounts unchanged.\nOrigin: %s\nBackup: %s\n' "$origin" "$backup"
echo "Next: bash deploy/smoke.sh $ct $node '$origin' --write"
