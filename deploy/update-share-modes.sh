#!/usr/bin/env bash
# Targeted standalone node update; no mount, unit policy or guest changes.
set -Eeuo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
[[ $EUID == 0 && -t 0 && $# == 0 ]] || { echo 'Run interactively as standalone Proxmox root.' >&2; exit 2; }
sha256sum --quiet -c deploy/SHA256SUMS
host=/opt/pveshare-api
[[ -d $host && ! -L $host && $(stat -c '%u:%a' "$host") == 0:755 ]]
[[ $(readlink -f /usr/local/sbin/pveshare) == "$host/pve_share_manager.sh" ]]
python3 -I -B -c 'import sys;sys.path.insert(0,"/opt/pveshare-api");import config_manager as c;print("Standalone node:",c.check_standalone())'
units=(pveshare-api.service pveshare-write-broker.socket pveshare-queue-worker.service)
for unit in "${units[@]}"; do systemctl is-active --quiet "$unit"; done
files=(pve_share_manager.sh startup_apply.py)
old=(d8fcbf8564f0aadef99398c1d7c300249639f982891cb7a45097884a32170a95 dc0b88032e205f9dfc8e73dd092d1a366d67476fc71f9683c4b5c486a8dce2bf)
current=0
for i in "${!files[@]}"; do
  f=${files[$i]}
  [[ -f $host/$f && ! -L $host/$f && $(stat -c %u "$host/$f") == 0 ]]
  got=$(sha256sum "$host/$f"); got=${got%% *}
  want=$(sha256sum "v2/$f"); want=${want%% *}
  if [[ $got == "$want" ]]; then current=$((current+1))
  elif [[ $got != "${old[$i]}" ]]; then
    echo "Unrecognized installed $f; inspect before updating." >&2; exit 1
  fi
done
[[ $current == 0 || $current == 2 ]] || { echo 'Mixed installed versions; inspect before updating.' >&2; exit 1; }
if [[ $current == 2 ]]; then echo 'Share-mode payload already installed.'; exit 0; fi
idle_queue(){
  python3 -I -B - <<'PY'
import sys
sys.path.insert(0,"/opt/pveshare-api")
import queue_worker as qw
with qw.production_store() as store:
    listing=store.list()
    if listing["errors"] or any(r["state"]["status"] in ("queued","running","uncertain") for r in listing["operations"]):
        raise SystemExit("Queue active or uncertain; inspect before update.")
    if qw.possible_registration(store.node,store.catalog(),store.attachments(),listing["operations"]):
        raise SystemExit("Automatic registration pending; inspect before update.")
PY
}
echo 'Pause all management, native guest and mount operations. Only node management services will restart.'
read -rp 'Type UPDATE: ' answer
[[ $answer == UPDATE ]] || exit 1
idle_queue
backup=$(mktemp -d /root/pveshare-share-modes.XXXXXX)
echo "Private backup: $backup"
trap 'echo "Update interrupted; keep management paused and inspect node services and backup: $backup" >&2' ERR
for f in "${files[@]}"; do cp -p "$host/$f" "$backup/$f"; done
systemctl stop pveshare-api.service pveshare-write-broker.socket
[[ -z $(systemctl list-units --no-legend --plain --state=activating,active,deactivating 'pveshare-write-broker@*.service') ]]
idle_queue
systemctl stop pveshare-queue-worker.service
idle_queue
# No processes may be operating on the managed node resources.
(
  for lock in global-config registration attachments; do
    exec {fd}>"/run/lock/share-manager/$lock.lock"
    flock -w 30 -x "$fd"
  done
  for f in "${files[@]}"; do
    temp=$(mktemp "$host/.$f.XXXXXX")
    perm=0644; [[ $f != pve_share_manager.sh ]] || perm=0755
    install -o root -g root -m "$perm" "v2/$f" "$temp"
    mv -T -- "$temp" "$host/$f"
  done
  python3 -I -B -c 'import sys;sys.path.insert(0,"/opt/pveshare-api");import startup_apply as a;a.verify_cli()'
)
systemctl start pveshare-write-broker.socket pveshare-api.service pveshare-queue-worker.service
for unit in "${units[@]}"; do systemctl is-active --quiet "$unit"; done
echo 'Share mode compatibility installed. No shares remounted or guests restarted.'
echo 'Verify inventory: pveshare --json status'
