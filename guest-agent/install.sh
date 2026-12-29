#!/usr/bin/env bash
# Run as root inside the Linux VM, from a reviewed repository checkout.
set -Eeuo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
[[ $EUID == 0 && $# -ge 2 && $# -le 4 ]] || {
  echo 'Usage: sudo bash guest-agent/install.sh HTTPS_ORIGIN VMID [MOUNT_ROOT=/mnt] [DESKTOP_USER]' >&2; exit 2;
}
for cmd in python3 systemctl mount umount install; do command -v "$cmd" >/dev/null; done
endpoint=$1 vmid=$2 root=${3:-/mnt} desktop=${4:-}
python3 - "$endpoint" "$vmid" "$root" "$desktop" <<'PY'
import sys,re,pwd
from urllib.parse import urlsplit
from pathlib import Path
url,vmid,root,user=sys.argv[1:]
u=urlsplit(url)
assert u.scheme=="https" and u.hostname and not u.username and not u.password and not u.path and not u.query and not u.fragment and not any(c.isspace() for c in url)
assert re.fullmatch(r"[1-9][0-9]{0,8}",vmid)
p=Path(root);assert str(p)==root and ".." not in p.parts and (p==Path("/mnt") or Path("/mnt") in p.parents)
if user:assert pwd.getpwnam(user).pw_uid!=0
PY
read -rsp 'Paste the guest enrollment token (shown once): ' token; echo
[[ $token =~ ^[a-f0-9]{64}$ ]] || { echo 'Invalid token' >&2; exit 1; }
for path in /etc/pveshare-guest-agent /var/lib/pveshare-guest-agent; do
  if [[ -e $path || -L $path ]]; then [[ -d $path && ! -L $path && $(stat -c '%u:%a' "$path") == 0:700 ]] || exit 1; fi
done
install -d -o root -g root -m 0700 /etc/pveshare-guest-agent /var/lib/pveshare-guest-agent
for path in /usr/local/sbin/pveshare-guest-agent /etc/systemd/system/pveshare-guest-agent.service /etc/systemd/system/pveshare-guest-agent.timer /etc/pveshare-guest-agent/config.json /etc/pveshare-guest-agent/token; do
  [[ ! -L $path && ( ! -e $path || -f $path && $(stat -c %u "$path") == 0 ) ]] || exit 1
done
systemctl stop pveshare-guest-agent.timer 2>/dev/null || :
systemctl stop pveshare-guest-agent.service 2>/dev/null || :
if systemctl is-active --quiet pveshare-guest-agent.service; then echo "Agent still running; stop safely before reinstall." >&2; exit 1; fi
# Replace local config and token only after validation; no token in argv.
tmp=$(mktemp -d /etc/pveshare-guest-agent/.install.XXXXXX)
trap 'rm -rf -- "$tmp"' EXIT
python3 - "$endpoint" "$vmid" "$root" "$desktop" >"$tmp/config.json" <<'PY'
import json,sys
print(json.dumps(dict(zip(("endpoint","vmid","mount_root","desktop_user"),sys.argv[1:]))))
PY
printf '%s\n' "$token" >"$tmp/token"; unset token
mv -T "$tmp/config.json" /etc/pveshare-guest-agent/config.json
mv -T "$tmp/token" /etc/pveshare-guest-agent/token
install -o root -g root -m 0755 agent.py /usr/local/sbin/pveshare-guest-agent
for f in pveshare-guest-agent.{service,timer}; do install -o root -g root -m 0644 "$f" "/etc/systemd/system/$f"; done
systemctl daemon-reload
systemctl enable --now pveshare-guest-agent.timer
systemctl start --no-block pveshare-guest-agent.service
echo 'Installed. Check: systemctl status pveshare-guest-agent.timer; sudo pveshare-guest-agent status'
