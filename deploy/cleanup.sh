#!/usr/bin/env bash
# Inventory first; archive only an explicitly selected inactive project installation.
set -Eeuo pipefail
umask 077
[[ $EUID == 0 ]] || { echo 'Run on Proxmox as root.'; exit 1; }
[[ ${1:-} == '' || ${1:-} == --apply ]] || { echo 'Usage: cleanup.sh [--apply]'; exit 2; }
units=(pveshare-guest-reader.socket pveshare-api.service pveshare-write-broker.socket pveshare-api-broker.socket pveshare-queue-worker.service pveshare-watcher.service)
files=(pveshare-guest-reader.socket pveshare-guest-reader@.service pveshare-api.service pveshare-write-broker.socket pveshare-write-broker@.service pveshare-api-broker.socket pveshare-api-broker@.service pveshare-queue-worker.service pveshare-watcher.service)
paths=(/opt/pveshare-api /opt/pveshare-watcher /etc/pveshare-api /etc/share_manager /etc/pve/share-manager /usr/local/sbin/pveshare /run/pveshare-api)
echo 'Project paths (no credential contents):'
for p in "${paths[@]}"; do [[ ! -e $p && ! -L $p ]] || ls -ld -- "$p"; done
systemctl list-units --all 'pveshare*' 'share-manager*' --no-pager
echo 'Guest inventory (review temporary IDs manually):'
pct list
qm list
echo 'NAS mount inventory:'
findmnt -rn -o TARGET,SOURCE,FSTYPE | awk '$1=="/mnt/nas" || index($1,"/mnt/nas/")==1 || $3=="cifs"'
echo 'Project configuration filenames:'
for p in /etc/share_manager /etc/pve/share-manager; do [[ ! -d $p ]] || find "$p" -maxdepth 4 -type f -print; done
[[ ${1:-} == --apply ]] || { echo 'Inventory only. Review before --apply.'; exit 0; }
[[ -t 0 ]] || exit 1
die(){ echo "$*" >&2; exit 1; }
# Refuse to destroy attached or mounted shares; decommission through normal CLI first.
if findmnt -rn -o TARGET | awk '$1=="/mnt/nas" || index($1,"/mnt/nas/")==1{found=1} END{exit !found}'; then die 'Mounted NAS path; decommission first.'; fi
for p in /etc/share_manager/shares /etc/pve/share-manager/attachments /etc/pve/share-manager/attachment-definitions; do
  [[ ! -d $p || -z $(find "$p" -type f -print -quit) ]] || die "Active or recorded registration/attachment: $p; decommission first."
done
[[ $(cat /etc/pve/.members | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d.get("version")==0 and "cluster" not in d)') == True ]] || die 'Standalone pmxcfs required.'
[[ ! -e /etc/pve/corosync.conf && ! -e /etc/corosync/corosync.conf ]] || die 'Cluster detected.'
# Never remove arbitrary executable installed by another project.
if [[ -e /usr/local/sbin/pveshare || -L /usr/local/sbin/pveshare ]]; then
  [[ -L /usr/local/sbin/pveshare ]] || die 'Unexpected CLI file; inspect manually.'
  case "$(readlink -f /usr/local/sbin/pveshare)" in /opt/pveshare-api/pve_share_manager.sh|/root/pve_share_manager.sh|/usr/local/sbin/pve_share_manager.sh) ;; *) die 'Unknown CLI target';; esac
fi
# Refuse nested mounts beneath any deletion path, even non-CIFS.
for p in "${paths[@]}"; do
  if [[ $p != /etc/pve/share-manager ]] && mountpoint -q "$p"; then die "Mountpoint at $p"; fi
  if findmnt -rn -o TARGET | awk -v p="$p" 'index($1,p"/")==1 {found=1} END{exit !found}'; then die "Nested mount under $p"; fi
done
echo 'Only listed project paths and exact unit files will be archived and removed. No guest, NAS data, or CLI target outside the project is deleted.'
read -rp 'Type CLEAN to proceed, after reviewing the inventory and stopping administrative changes: ' answer
[[ $answer == CLEAN ]] || exit 1
for unit in "${units[@]}"; do
  if [[ $(systemctl show "$unit" -p LoadState --value) != not-found ]]; then systemctl disable --now "$unit"; fi
done
# Require a readable terminal queue before removing its records.
if [[ -d /etc/pve/share-manager/operations ]]; then
  rootdir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
  (cd "$rootdir/v2"; /usr/bin/python3 -B - <<'QUEUE'
import config_manager as cm
import operation_queue as q
node=cm.check_standalone()
with cm.local_writer_lock(q.LOCK):
    store=q.Store(q.DIRECTORY,node,cm.check_standalone,lambda:cm.list_definitions(cm.DEFAULT_DIRECTORY))
    result=store.list()
    if result["errors"] or any(r["state"]["status"] in ("queued","running","uncertain") for r in result["operations"]):
        raise SystemExit("Queue pending/uncertain or malformed; inspect before cleanup")
QUEUE
  )
fi
# Socket-activated instances can still be running. Wait for administrator inspection.
if systemctl list-units --state=running --no-legend 'pveshare-api-broker@*' 'pveshare-write-broker@*' 'pveshare-guest-reader@*' | grep -q .; then die 'Broker instances running; retry after they exit.'; fi
backup=$(mktemp -d /root/pveshare-cleanup.XXXXXX)
archive=()
for p in "${paths[@]}"; do [[ ! -e $p && ! -L $p ]] || archive+=("${p#/}"); done
for unit in "${files[@]}"; do
  p=/etc/systemd/system/$unit
  [[ ! -d $p.d ]] || die "Unit override requires manual review: $p.d"
  [[ ! -e $p && ! -L $p ]] || archive+=("${p#/}")
done
if (( ${#archive[@]} )); then
  tar --numeric-owner -C / -cf "$backup/install.tar" -- "${archive[@]}"
  tar -tf "$backup/install.tar" >/dev/null
  for p in "${archive[@]}"; do rm -rf -- "/$p"; done
fi
systemctl daemon-reload
if getent passwd pveshare-api >/dev/null; then userdel pveshare-api; fi
if getent group pveshare-api >/dev/null; then groupdel pveshare-api; fi
echo "Backup (root only): $backup"
echo 'Inspect and separately remove only approved disposable CTs/VMs; no automatic guest destruction.'
