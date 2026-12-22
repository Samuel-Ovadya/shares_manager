#!/usr/bin/env bash
# Deliberate real lifecycle test on an approved disposable NAS share and stopped guest.
set -Eeuo pipefail
[[ $EUID == 0 && -t 0 && ( $# == 7 || ( $# == 9 && $8 == --reuse && $9 =~ ^[a-f0-9]{32}$ ) ) ]] || { echo 'Usage: lifecycle-smoke.sh WEBAPP_CT NODE ORIGIN NAS_SERVER NAS_SHARE lxc|vm GUEST_ID [--reuse SHARE_ID]'; exit 2; }
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
ct=$1 node=$2 origin=$3 server=$4 name=$5 typ=$6 guest=$7
[[ $ct =~ ^[1-9][0-9]{0,8}$ && $guest =~ ^[1-9][0-9]{0,8}$ && $ct != "$guest" ]]
case "$typ" in lxc) cmd=pct; path=/mnt/pveshare-e2e;; vm) cmd=qm; path='';; *) exit 2;; esac
[[ $("$cmd" status "$guest") == 'status: stopped' ]] || { echo 'Disposable guest must be stopped.'; exit 1; }
cfg=$("$cmd" config "$guest")
grep -Eq '^tags: ([^;]+;)*pveshare-e2e(;[^;]+)*$' <<<"$cfg" || { echo 'The disposable guest must have the exact pveshare-e2e tag.'; exit 1; }
echo "Will mount NAS share $server/$name, attach it to stopped test $typ $guest, enable and disable project startup units, then detach and remove local registration. No NAS file writes or guest start. Do not use a production share."
read -rp 'Type LIFECYCLE to authorize the complete test: ' answer
[[ $answer == LIFECYCLE ]] || exit 1
phase=create
sid=$(python3 -c 'import uuid; print(uuid.uuid4().hex)')
if [[ $# == 9 ]]; then
  phase=reuse
  sid=$9
fi
echo "Disposable desired share ID: $sid"
trap 'echo "Test interrupted, inspect the operation states and share ID $sid before retrying. No automatic destructive rollback." >&2' ERR
/usr/bin/python3 -E -s -B deploy/http-smoke-client.py "$ct" "$node" "$origin" "$phase" "$sid" "$name" "$server" "$typ" "$guest" "$path"
# Prompt on the Proxmox host, never over HTTP.
python3 -B /opt/pveshare-api/credential_guard.py provision "$sid"
[[ $("$cmd" status "$guest") == 'status: stopped' && $("$cmd" config "$guest") == "$cfg" ]] || { echo 'Guest changed; refusing.'; exit 1; }
/usr/bin/python3 -E -s -B deploy/http-smoke-client.py "$ct" "$node" "$origin" cycle "$sid" "$name" "$server" "$typ" "$guest" "$path"
[[ $("$cmd" status "$guest") == 'status: stopped' ]]
echo "Inspect retained desired share $sid and queue evidence before eventual cleanup."
