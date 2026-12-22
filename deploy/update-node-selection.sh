#!/usr/bin/env bash
# Standalone in-place update of multi-node selection (no worker replacement).
set -Eeuo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
[[ $EUID == 0 && $# == 1 && $1 =~ ^[1-9][0-9]{2,8}$ ]] || {
  echo 'Usage: bash deploy/update-node-selection.sh CTID' >&2; exit 2;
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
# If the known previous live-controls updater was not run, it also deploys
# this revision's checklist modules. It refuses an unexpected worker version.
if [[ ! -f "$host/queue_worker.py" || $(sha256sum "$host/queue_worker.py" | cut -d' ' -f1) != $(sha256sum v2/queue_worker.py | cut -d' ' -f1) ]]; then
  echo 'Current live-controls worker not installed; running its guarded updater.'
  exec bash deploy/update-live-controls.sh "$ct"
fi
host_files=(config_manager.py cluster_transaction.py web_write_broker.py)
ct_files=(write-client.mjs public/index.html public/app.js public/style.css)
[[ -d "$host" && ! -L "$host" && $(stat -c %u "$host") == 0 ]]
for f in "${host_files[@]}"; do
  [[ -f "$host/$f" && ! -L "$host/$f" && $(stat -c %u "$host/$f") == 0 ]]
done
pct exec "$ct" -- sh -ec 'for d in /opt/pveshare-web/dashboard /opt/pveshare-web/dashboard/public; do test -d "$d" && test ! -L "$d" && test "$(stat -c %u "$d")" = 0; done; for f in "$@"; do test -f "$f" && test ! -L "$f" && test "$(stat -c %u "$f")" = 0; done' sh "${ct_files[@]/#/$dashboard/}"
pct exec "$ct" -- rc-service pveshare-web status
echo 'Update the assignment API and WebApp checklist. Existing worker stays running.'
echo 'No reinstall, credential changes, guest changes, queue changes or origin changes.'
echo 'SMB credentials will travel in plaintext between WebApp and node over private HTTP.'
echo 'Restrict both links to trusted systems; use HTTPS through Traefik from the browser.'
read -rp 'No concurrent operator changes; type UPDATE to proceed: ' confirm
[[ $confirm == UPDATE ]] || exit 1
backup=$(mktemp -d /root/pveshare-node-selection.XXXXXX)
mkdir -p "$backup/host" "$backup/ct/public"
for f in "${host_files[@]}"; do cp -p "$host/$f" "$backup/host/$f"; done
for f in "${ct_files[@]}"; do pct pull "$ct" "$dashboard/$f" "$backup/ct/$f"; done
echo "Backup: $backup"
trap 'echo "Update interrupted; original files retained at $backup. Inspect service before retrying." >&2' ERR
pct exec "$ct" -- rc-service pveshare-web stop
systemctl stop pveshare-api.service pveshare-write-broker.socket
if [[ -n $(systemctl list-units --no-legend --plain --state=activating,active,deactivating 'pveshare-write-broker@*.service') ]]; then
  echo 'Write broker still active; refusing code replacement.' >&2
  systemctl start pveshare-write-broker.socket pveshare-api.service
  pct exec "$ct" -- rc-service pveshare-web start
  exit 1
fi
for f in "${host_files[@]}"; do
  temp=$(mktemp "$host/.$f.XXXXXX")
  install -o root -g root -m "$(stat -c %a "$host/$f")" "v2/$f" "$temp"
  mv -T "$temp" "$host/$f"
done
for f in "${ct_files[@]}"; do
  pct push "$ct" "webapp/$f" "$dashboard/$f" --perms 0644
  pct exec "$ct" -- chown root:root "$dashboard/$f"
done
systemctl start pveshare-write-broker.socket pveshare-api.service
pct exec "$ct" -- sh -ec 'su -s /bin/sh -c "test -r /opt/pveshare-web/dashboard/write-client.mjs && test -r /opt/pveshare-web/dashboard/public/index.html && test -r /opt/pveshare-web/dashboard/public/app.js && test -r /opt/pveshare-web/dashboard/public/style.css" pveshare-web; rc-service pveshare-web start'
sleep 3
pct exec "$ct" -- rc-service pveshare-web status
for unit in pveshare-api.service pveshare-write-broker.socket pveshare-queue-worker.service; do
  systemctl is-active --quiet "$unit"
done
echo 'PASS: Node selection installed; refresh the browser and test the checklist.'
