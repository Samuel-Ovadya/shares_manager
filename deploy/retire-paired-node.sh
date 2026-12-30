#!/usr/bin/env bash
# Local half of node decommissioning: revoke remote API access without
# modifying guest mounts, service policies, the write broker, or queued work.
set -Eeuo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
die(){ echo "$*" >&2; exit 1; }
[[ $EUID == 0 && $# == 1 && $1 =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$ ]] || die 'Usage (root): bash deploy/retire-paired-node.sh EXPECTED_NODE'
sha256sum --quiet -c deploy/SHA256SUMS
root=/etc/pveshare-api
unit=pveshare-api.service
[[ -d $root && ! -L $root && $(stat -c '%u:%a' "$root") == 0:700 ]] || die 'Unsafe node API directory.'
[[ -f $root/api.conf && ! -L $root/api.conf && $(stat -c %u "$root/api.conf") == 0 ]] || die 'Unsafe node API configuration.'
[[ $(grep -c '^PVESHARE_API_NODE=' "$root/api.conf") == 1 && $(sed -n 's/^PVESHARE_API_NODE=//p' "$root/api.conf") == "$1" ]] || die 'Expected node does not match local API configuration.'
[[ $(systemctl show "$unit" -p User --value) == pveshare-api && $(systemctl show "$unit" -p ExecStart --value) == *"--identity-dir"* ]] || die 'Paired node API required.'
lock=$root/.rotation.lock
[[ ! -L $lock && ( ! -e $lock || ( -f $lock && $(stat -c '%u:%a:%h' "$lock") == 0:600:1 ) ) ]] || die 'Unsafe rotation lock.'
exec 9>>"$lock"
flock -n 9 || die 'A node rotation is running; finish or interrupt it under administrator supervision.'
for d in paired rotation; do
  if [[ -e $root/$d || -L $root/$d ]]; then
    [[ -d $root/$d && ! -L $root/$d && $(stat -c '%u:%a' "$root/$d") == 0:700 ]] || die 'Unsafe identity or transaction directory.'
  fi
done
echo "Retiring remote API access on $1 only."
echo 'Revoke dynamic WebApp trust first. Root-paired nodes require coordinated offline recovery.'
echo 'Pause management activity. Guest startup, existing mounts and queued operations will not be modified.'
read -r -p 'Type RETIRE to stop and disable the node API: ' answer </dev/tty
[[ $answer == RETIRE ]] || die 'Cancelled.'
# Stop the listener before moving credentials. Disabling prevents boot-time
# activation; moving LoadCredential sources prevents accidental manual starts.
systemctl stop "$unit"
systemctl disable "$unit"
if systemctl is-active --quiet "$unit"; then die 'Node API still active; refusing to move identity.'; fi
if [[ -d $root/paired || -d $root/rotation ]]; then
  backup=$(mktemp -d "$root/.retired.XXXXXX")
  echo "Private retirement archive: $backup"
  for d in paired rotation; do
    if [[ -d $root/$d ]]; then mv -T -- "$root/$d" "$backup/$d"; fi
  done
  sync -f "$root"
fi
echo 'Local node API stopped and disabled. No guest, share or queue changes made.'
echo 'Do not restore archived credentials to re-enroll a revoked node.'
echo 'To return a revoked dynamic node to service, generate a new identity with paired-node-transport.sh prepare-node, start the existing paired unit and enroll using a fresh WebApp invitation.'
