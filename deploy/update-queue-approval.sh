#!/usr/bin/env bash
# Upgrade one existing node's root web-write broker; no mount/guest mutations.
set -Eeuo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
[[ $EUID == 0 && $# == 0 && -t 0 ]] || { echo 'Run interactively as root on a paired Proxmox node.' >&2; exit 1; }
sha256sum --quiet -c deploy/SHA256SUMS
cfg=/etc/pveshare-api
target=/opt/pveshare-api/web_write_broker.py
[[ -d $cfg && ! -L $cfg && $(stat -c '%u:%a' "$cfg") == 0:700 ]]
[[ -d /opt/pveshare-api && ! -L /opt/pveshare-api && $(stat -c '%u:%a' /opt/pveshare-api) == 0:755 ]]
[[ -f $target && ! -L $target && $(stat -c '%u:%a' "$target") == 0:644 ]]
[[ $(systemctl show pveshare-api.service -p ExecStart --value) == *"--identity-dir"* ]]
systemctl is-active --quiet pveshare-write-broker.socket
echo 'Pause WebApp management, finish all in-flight prepares/enqueues and do not run concurrent node updates.'
echo 'Previously issued web approvals must be prepared again. Persisted queue entries, services and mounts are unchanged.'
read -rp 'Type UPDATE: ' answer
[[ $answer == UPDATE ]] || exit 1
backup=$(mktemp -d /root/pveshare-queue-approval-backup.XXXXXX)
cp -p -- "$target" "$backup/"
echo "Broker backup: $backup"
python3 -I - <<'PYKEY'
import os,stat
p="/etc/pveshare-api/queue-approval.key"
try:
    fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
except FileExistsError:
    fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as f:
        s=os.fstat(f.fileno())
        if not stat.S_ISREG(s.st_mode) or s.st_uid or stat.S_IMODE(s.st_mode)!=0o600 or s.st_nlink!=1 or s.st_size!=32:
            raise SystemExit("Unsafe existing approval key; inspect manually.")
else:
    with os.fdopen(fd,"wb") as f:
        f.write(os.urandom(32));f.flush();os.fsync(f.fileno())
PYKEY
tmp=$(mktemp /opt/pveshare-api/.web-write-broker.XXXXXX)
trap 'rm -f -- "$tmp"' EXIT
install -o root -g root -m 0644 v2/web_write_broker.py "$tmp"
mv -T -- "$tmp" "$target"
echo 'Root broker upgraded. New socket-activated broker instances use the updated code; no service restart required.'
