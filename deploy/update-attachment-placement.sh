#!/usr/bin/env bash
# Standalone in-place update of the guest inventory, attachment placement and guarded worker.
set -Eeuo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
[[ $EUID == 0 && $# == 1 && $1 =~ ^[1-9][0-9]{2,8}$ ]] || {
  echo 'Usage: bash deploy/update-attachment-placement.sh CTID' >&2; exit 2;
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
host_files=(pve_share_manager.sh config_manager.py cluster_transaction.py credential_guard.py watcher.py queue_worker.py cluster_preview_worker.py share_apply.py startup_apply.py startup_guard.py web_write_broker.py attachment_manager.py attachment_apply.py attachment_startup.py operation_queue.py)
ct_files=(server.mjs write-client.mjs guest-agents.mjs public/index.html public/app.js public/style.css)
[[ -d "$host" && ! -L "$host" && $(stat -c %u "$host") == 0 ]]
for f in "${host_files[@]}"; do
  [[ -f "$host/$f" && ! -L "$host/$f" && $(stat -c %u "$host/$f") == 0 ]]
done
pct exec "$ct" -- sh -ec 'for d in /opt/pveshare-web/dashboard /opt/pveshare-web/dashboard/public; do test -d "$d" && test ! -L "$d" && test "$(stat -c %u "$d")" = 0; done; for f in "$@"; do if { [ "$f" = /opt/pveshare-web/dashboard/guest-agents.mjs ] || [ "$f" = /opt/pveshare-web/dashboard/guest-agent.tar.gz ]; } && [ ! -e "$f" ] && [ ! -L "$f" ]; then continue; fi; test -f "$f" && test ! -L "$f" && test "$(stat -c %u "$f")" = 0; done' sh "${ct_files[@]/#/$dashboard/}" "$dashboard/guest-agent.tar.gz"
pct exec "$ct" -- rc-service pveshare-web status
echo 'Update attachment placement, guarded guest lifecycle API, CLI, queue worker and WebApp.'
echo 'No reinstall, guest changes, credential changes or origin changes. New automatic registrations can be queued after restart.'
echo 'SMB credentials will travel in plaintext between WebApp and node over private HTTP.'
echo 'Restrict both links to trusted systems; use HTTPS through Traefik from the browser.'
read -rp 'No concurrent operator changes; type UPDATE to proceed: ' confirm
[[ $confirm == UPDATE ]] || exit 1
backup=$(mktemp -d /root/pveshare-attachment-placement.XXXXXX)
mkdir -p "$backup/host" "$backup/ct/public"
for f in "${host_files[@]}"; do cp -p "$host/$f" "$backup/host/$f"; done
for f in "${ct_files[@]}"; do if pct exec "$ct" -- test -f "$dashboard/$f"; then pct pull "$ct" "$dashboard/$f" "$backup/ct/$f"; elif [[ $f != guest-agents.mjs ]]; then exit 1; fi; done
if pct exec "$ct" -- test -f "$dashboard/guest-agent.tar.gz"; then pct pull "$ct" "$dashboard/guest-agent.tar.gz" "$backup/ct/guest-agent.tar.gz"; fi
bash deploy/build-guest-agent-bundle.sh "$backup/guest-agent.tar.gz"
echo "Backup: $backup"
trap 'echo "Update interrupted; original files retained at $backup. Inspect service before retrying." >&2' ERR
# Accept only known worker implementations. The automatic worker requires
# an additional idle/no-registration-intent barrier before SIGTERM.
old_worker=b48ca56a274780942d90a3b53d8746825bfe91ef56eefbc46edf6dceffe63e99
auto_worker=a6c70eedc439c284aaf2e4b643323a110d45197ddf866bd2f1187ce6f430ad4a
previous_worker=9299f8d7d7419b84cc36c673a7ff19487f9602bbb703a7cbbfee0398d1ae93a0
installed_worker=$(sha256sum "$host/queue_worker.py" | cut -d' ' -f1)
new_worker=$(sha256sum v2/queue_worker.py | cut -d' ' -f1)
[[ $installed_worker == "$old_worker" || $installed_worker == "$auto_worker" || $installed_worker == "$previous_worker" || $installed_worker == "$new_worker" ]] || {
  echo 'Unexpected worker revision; inspect rather than interrupting a potentially automatic operation.' >&2; exit 1;
}
pct exec "$ct" -- rc-service pveshare-web stop
systemctl stop pveshare-api.service pveshare-write-broker.socket
idle_queue(){
  python3 -B - "$installed_worker" "$old_worker" <<'PYQUEUE'
import sys
sys.path.insert(0,"/opt/pveshare-api")
import queue_worker
with queue_worker.production_store() as store:
    listing=store.list()
    if listing["errors"] or any(r["state"]["status"] in ("queued","running") for r in listing["operations"]):
        raise SystemExit("Queue not idle; inspect operations before upgrade.")
    if sys.argv[1] != sys.argv[2] and queue_worker.possible_registration(
            store.node,store.catalog(),store.attachments(),listing["operations"]):
        raise SystemExit("Automatic registration pending; wait for the worker before upgrading.")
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
pct push "$ct" "$backup/guest-agent.tar.gz" "$dashboard/guest-agent.tar.gz" --perms 0644
pct exec "$ct" -- chown root:root "$dashboard/guest-agent.tar.gz"
systemctl start pveshare-write-broker.socket pveshare-api.service pveshare-queue-worker.service
pct exec "$ct" -- sh -ec 'su -s /bin/sh -c "test -r /opt/pveshare-web/dashboard/write-client.mjs && test -r /opt/pveshare-web/dashboard/public/index.html && test -r /opt/pveshare-web/dashboard/public/app.js && test -r /opt/pveshare-web/dashboard/public/style.css" pveshare-web; rc-service pveshare-web start'
sleep 3
pct exec "$ct" -- rc-service pveshare-web status
for unit in pveshare-api.service pveshare-write-broker.socket pveshare-queue-worker.service; do
  systemctl is-active --quiet "$unit"
done
echo 'PASS: Attachment placement installed; refresh the browser and select a disposable guest.'
