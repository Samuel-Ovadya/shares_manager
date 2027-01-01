#!/usr/bin/env bash
# Coordinated guest-identity rollout. Does not edit PVE guest configurations,
# start/stop guests, mount/unmount shares or automatically adopt records.
set -Eeuo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
[[ $EUID == 0 && -t 0 ]] || { echo 'Run interactively as Proxmox root.' >&2; exit 1; }
mode=both
case "${1:-}" in
  --node-only) [[ $# == 1 ]]; mode=node; ct= ;;
  --web-only) [[ $# == 2 && $2 =~ ^[1-9][0-9]{2,8}$ ]]; mode=web; ct=$2 ;;
  *) [[ $# == 1 && $1 =~ ^[1-9][0-9]{2,8}$ ]] || { echo 'Usage: update-guest-identity.sh CTID | --node-only | --web-only CTID'; exit 2; }; ct=$1 ;;
esac
sha256sum --quiet -c deploy/SHA256SUMS
host=/opt/pveshare-api
dashboard=/opt/pveshare-web/dashboard
host_files=(guest_identity.py pve_share_manager.sh attachment_manager.py attachment_apply.py startup_apply.py watcher.py web_write_broker.py)
web_files=(server.mjs node-client.mjs write-client.mjs guest-agents.mjs paired-registry.mjs public/app.js public/index.html public/style.css)
units=(pveshare-api.service pveshare-write-broker.socket pveshare-queue-worker.service)
if [[ $mode != web ]]; then
  [[ -d $host && ! -L $host && $(stat -c '%u:%a' "$host") == 0:755 ]]
  [[ $(systemctl show pveshare-api.service -p ExecStart --value) == *"--identity-dir"* ]]
  for f in "${host_files[@]}"; do
    if [[ $f == guest_identity.py && ! -e $host/$f && ! -L $host/$f ]]; then continue; fi
    [[ -f $host/$f && ! -L $host/$f && $(stat -c %u "$host/$f") == 0 ]]
  done
  if [[ $mode == both ]]; then
    python3 -I -B -c 'import sys;sys.path.insert(0,"/opt/pveshare-api");import config_manager as c;print("Standalone node:",c.check_standalone())'
  fi
  for unit in "${units[@]}"; do systemctl is-active --quiet "$unit"; done
  # Required by the previous security batch; create no new secrets here.
  [[ -f /etc/pveshare-api/queue-approval.key && ! -L /etc/pveshare-api/queue-approval.key && $(stat -c '%u:%a:%s' /etc/pveshare-api/queue-approval.key) == 0:600:32 ]] || {
    echo 'First run bash deploy/update-queue-approval.sh on this node.' >&2; exit 1;
  }
fi
if [[ $mode != node ]]; then
  conf=$(timeout 15s pct config "$ct")
  grep -qx 'tags: pveshare-web-bootstrap' <<<"$conf"
  grep -qx 'hostname: pveshare-web' <<<"$conf"
  grep -qx 'unprivileged: 1' <<<"$conf"
  [[ $(timeout 15s pct status "$ct") == 'status: running' ]]
  timeout 15s pct exec "$ct" -- sh -ec '
    for d in /opt/pveshare-web/dashboard /opt/pveshare-web/dashboard/public /etc/pveshare-web; do test -d "$d" && test ! -L "$d" && test "$(stat -c %u "$d")" = 0; done
    test "$(stat -c "%u:%a" /var/lib/pveshare-web)" = "$(id -u pveshare-web):700"
    test ! -L /var/lib/pveshare-web
    test ! -L /etc/pveshare-web/admin-auth.enabled && test "$(cat /etc/pveshare-web/admin-auth.enabled)" = 1
    for f in "$@"; do test -f "$f" && test ! -L "$f" && test "$(stat -c %u "$f")" = 0; done
  ' sh "${web_files[@]/#/$dashboard/}"
  timeout 15s pct exec "$ct" -- cat /etc/pveshare-web/nodes.json | python3 -I -c 'import sys,json;d=json.load(sys.stdin);assert d.get("transport")=="paired-https" and d.get("enable_writes") is True'
fi
echo 'Pause all management and native guest/mount/migration operations. No live guests or mounts will be restarted.'
echo 'Existing unbound attachments will be blocked until individually adopted. Existing guest tokens need rotation; policies must be reviewed.'
echo 'For clusters, keep the WebApp stopped, update every node with --node-only, adopt, then resume all nodes and use --web-only.'
read -rp 'Type UPDATE: ' answer
[[ $answer == UPDATE ]] || exit 1
backup=$(mktemp -d /root/pveshare-guest-identity.XXXXXX)
mkdir -p "$backup/node" "$backup/web/public"
echo "Private backup: $backup"
trap 'echo "Update interrupted. Keep management paused; inspect services and backup: $backup" >&2' ERR
if [[ $mode != web ]]; then
  for f in "${host_files[@]}"; do if [[ -f $host/$f ]]; then cp -p "$host/$f" "$backup/node/$f"; fi; done
fi
if [[ $mode != node ]]; then
  # A cluster WebApp may already be stopped during the coordinated cutover.
  if pct exec "$ct" -- rc-service pveshare-web status >/dev/null; then pct exec "$ct" -- rc-service pveshare-web stop; fi
  for f in "${web_files[@]}"; do pct pull "$ct" "$dashboard/$f" "$backup/web/$f"; done
  state=/var/lib/pveshare-web/guest-agents.json
  if pct exec "$ct" -- test -e "$state"; then
    pct exec "$ct" -- test ! -L "$state"
    pct pull "$ct" "$state" "$backup/guest-agents.json"
    chmod 600 "$backup/guest-agents.json"
  fi
fi
idle_queue(){
  python3 -I -B - <<'PY'
import sys
sys.path.insert(0,"/opt/pveshare-api")
import cluster_catalog as cc, cluster_transaction as ct, queue_worker as qw
import attachment_manager as am, config_manager as cm
scope=cc.scope()
if scope.mode=="clustered":
    listing=ct.transact({"command":"queue-list","node":scope.node})
    records=cm.list_definitions(cm.DEFAULT_DIRECTORY)
    attachments=am.list_definitions()
else:
    with qw.production_store() as store:
        listing=store.list()
        records=store.catalog();attachments=store.attachments()
if listing["errors"] or any(r["state"]["status"] in ("queued","running","uncertain") for r in listing["operations"]):
    raise SystemExit("Queue active or uncertain; inspect before update.")
if qw.possible_registration(scope.node,records,attachments,listing["operations"]):
    raise SystemExit("Automatic registration pending; inspect before update.")
PY
}
if [[ $mode != web ]]; then
  systemctl stop pveshare-api.service pveshare-write-broker.socket
  [[ -z $(systemctl list-units --no-legend --plain --state=activating,active,deactivating 'pveshare-write-broker@*.service') ]]
  idle_queue
  systemctl stop pveshare-queue-worker.service
  idle_queue
  for f in "${host_files[@]}"; do
    temp=$(mktemp "$host/.$f.XXXXXX")
    perm=0644; [[ $f != pve_share_manager.sh ]] || perm=0755
    install -o root -g root -m "$perm" "v2/$f" "$temp"
    mv -T -- "$temp" "$host/$f"
  done
fi
if [[ $mode != node ]]; then
  for f in "${web_files[@]}"; do
    pct push "$ct" "webapp/$f" "$dashboard/$f" --perms 0644
    pct exec "$ct" -- chown root:root "$dashboard/$f"
  done
fi
if [[ $mode == both ]]; then
  echo 'Node and WebApp updated, still paused. Adopt existing records from a second root terminal now, or leave them blocked.'
  echo 'Use guest_identity.py new-tag VMID, add the tag in Proxmox, then guest_identity.py adopt ATTACHMENT_ID on the owner.'
  read -rp 'Type RESUME to restart management services (unadopted records remain blocked): ' answer
  [[ $answer == RESUME ]]
  systemctl start pveshare-write-broker.socket pveshare-api.service pveshare-queue-worker.service
fi
if [[ $mode != node ]]; then
  pct exec "$ct" -- rc-service pveshare-web start
  pct exec "$ct" -- rc-service pveshare-web status
else
  echo 'Node services remain stopped. Resume only after every participating node is updated and adoption is complete.'
fi
echo 'Guest identity payload installed. No guest/mount change or live request performed.'
