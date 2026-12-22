#!/usr/bin/env bash
# Standalone in-place update of the live controls, local worker and guarded broker.
set -Eeuo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
[[ $EUID == 0 && $# == 1 && $1 =~ ^[1-9][0-9]{2,8}$ ]] || {
  echo 'Usage: bash deploy/update-live-controls.sh CTID' >&2; exit 2;
}
ct=$1
sha256sum -c deploy/SHA256SUMS
conf=$(pct config "$ct")
grep -qx 'tags: pveshare-web-bootstrap' <<<"$conf"
grep -qx 'hostname: pveshare-web' <<<"$conf"
grep -qx 'unprivileged: 1' <<<"$conf"
[[ $(pct status "$ct") == 'status: running' ]]
for unit in pveshare-api.service pveshare-write-broker.socket pveshare-queue-worker.service; do
  systemctl is-active --quiet "$unit"
done
# Refuse cluster or unexpected installation; no changes to config or credentials.
python3 -B -c 'import sys; sys.path.insert(0,"/opt/pveshare-api"); import config_manager as cm; print("Standalone node:",cm.check_standalone())'
host=/opt/pveshare-api
dashboard=/opt/pveshare-web/dashboard
host_files=(config_manager.py cluster_transaction.py credential_guard.py watcher.py queue_worker.py cluster_preview_worker.py share_apply.py startup_apply.py startup_guard.py web_write_broker.py)
ct_files=(server.mjs write-client.mjs public/index.html public/app.js public/style.css)
[[ -d "$host" && ! -L "$host" && $(stat -c %u "$host") == 0 ]]
for f in "${host_files[@]}"; do
  [[ -f "$host/$f" && ! -L "$host/$f" && $(stat -c %u "$host/$f") == 0 ]]
done
pct exec "$ct" -- sh -ec 'for d in /opt/pveshare-web/dashboard /opt/pveshare-web/dashboard/public; do test -d "$d" && test ! -L "$d" && test "$(stat -c %u "$d")" = 0; done; for f in "$@"; do test -f "$f" && test ! -L "$f" && test "$(stat -c %u "$f")" = 0; done' sh "${ct_files[@]/#/$dashboard/}"
pct exec "$ct" -- rc-service pveshare-web status
echo 'Update the node-local worker, guarded broker, and WebApp files.'
echo 'No reinstall, guest changes, credential changes or origin changes. New automatic registrations can be queued after restart.'
echo 'SMB credentials will travel in plaintext between WebApp and node over private HTTP.'
echo 'Restrict both links to trusted systems; use HTTPS through Traefik from the browser.'
read -rp 'No concurrent operator changes; type UPDATE to proceed: ' confirm
[[ $confirm == UPDATE ]] || exit 1
backup=$(mktemp -d /root/pveshare-live-controls.XXXXXX)
mkdir -p "$backup/host" "$backup/ct/public"
for f in "${host_files[@]}"; do cp -p "$host/$f" "$backup/host/$f"; done
for f in "${ct_files[@]}"; do pct pull "$ct" "$dashboard/$f" "$backup/ct/$f"; done
echo "Backup: $backup"
trap 'echo "Update interrupted; original files retained at $backup. Inspect service before retrying." >&2' ERR
# The previous worker has no autonomous submission path. Refuse unknown
# versions, so the idle check is sufficient once ingress is stopped.
old_worker=b48ca56a274780942d90a3b53d8746825bfe91ef56eefbc46edf6dceffe63e99
[[ $(sha256sum "$host/queue_worker.py" | cut -d' ' -f1) == "$old_worker" ]] || {
  echo 'Unexpected worker revision; inspect rather than interrupting a potentially automatic operation.' >&2; exit 1;
}
pct exec "$ct" -- rc-service pveshare-web stop
systemctl stop pveshare-api.service pveshare-write-broker.socket
idle_queue(){
  python3 -B - <<'PYQUEUE'
import sys
sys.path.insert(0,"/opt/pveshare-api")
import queue_worker
with queue_worker.production_store() as store:
    listing=store.list()
    if listing["errors"] or any(r["state"]["status"] in ("queued","running") for r in listing["operations"]):
        raise SystemExit("Queue not idle; inspect operations before upgrade.")
PYQUEUE
}
if [[ -n $(systemctl list-units --no-legend --plain --state=activating,active,deactivating 'pveshare-write-broker@*.service') ]] || ! idle_queue; then
  echo "An operation may still be active; upgrade refused." >&2
  systemctl start pveshare-write-broker.socket pveshare-api.service
  pct exec "$ct" -- rc-service pveshare-web start
  exit 1
fi
systemctl stop pveshare-queue-worker.service
idle_queue
for f in "${host_files[@]}"; do
  temp=$(mktemp "$host/.$f.XXXXXX")
  install -o root -g root -m "$(stat -c %a "$host/$f")" "v2/$f" "$temp"
  mv -T "$temp" "$host/$f"
done
for f in "${ct_files[@]}"; do
  pct push "$ct" "webapp/$f" "$dashboard/$f" --perms 0644
  pct exec "$ct" -- chown root:root "$dashboard/$f"
done
systemctl start pveshare-write-broker.socket pveshare-api.service pveshare-queue-worker.service
pct exec "$ct" -- sh -ec 'su -s /bin/sh -c "test -r /opt/pveshare-web/dashboard/write-client.mjs && test -r /opt/pveshare-web/dashboard/public/index.html && test -r /opt/pveshare-web/dashboard/public/app.js && test -r /opt/pveshare-web/dashboard/public/style.css" pveshare-web; rc-service pveshare-web start'
sleep 3
pct exec "$ct" -- rc-service pveshare-web status
for unit in pveshare-api.service pveshare-write-broker.socket pveshare-queue-worker.service; do
  systemctl is-active --quiet "$unit"
done
echo 'PASS: Live controls installed; refresh the browser and test on a disposable share and guest.'
