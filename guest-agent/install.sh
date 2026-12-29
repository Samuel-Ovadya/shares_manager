#!/usr/bin/env bash
# Run as root inside the Linux VM, from a reviewed repository checkout.
set -Eeuo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
[[ $EUID == 0 && $# -ge 2 && $# -le 4 ]] || {
  echo 'Usage: sudo bash guest-agent/install.sh HTTPS_ORIGIN VMID [MOUNT_ROOT=/mnt] [DESKTOP_USERS=comma,separated|none]' >&2; exit 2;
}
for cmd in python3 systemctl mount umount install; do command -v "$cmd" >/dev/null; done
endpoint=$1 vmid=$2 root=${3:-/mnt}
# The enrollment wrapper pipes the token to stdin, so use the controlling
# terminal for the one-time local user choice. No prompt during systemd sync.
if [[ $# == 4 ]]; then
  desktop=$4
else
  default=${SUDO_USER:-none}
  [[ $default != root && -n $default ]] || default=none
  if ! read -rp "Desktop users (comma-separated, or none) [$default]: " desktop </dev/tty; then
    echo 'No interactive terminal; specify desktop users or none as the fourth argument.' >&2
    exit 1
  fi
  desktop=${desktop:-$default}
fi
python3 - "$endpoint" "$vmid" "$root" "$desktop" <<'PY'
import sys,re,pwd
from urllib.parse import urlsplit
from pathlib import Path
url,vmid,root,user=sys.argv[1:]
u=urlsplit(url)
assert u.scheme=="https" and u.hostname and not u.username and not u.password and not u.path and not u.query and not u.fragment and not any(c.isspace() for c in url)
assert re.fullmatch(r"[1-9][0-9]{0,8}",vmid)
p=Path(root);assert str(p)==root and ".." not in p.parts and (p==Path("/mnt") or Path("/mnt") in p.parents)
users=[] if user in ("","none") else [x.strip() for x in user.split(",")]
assert len(users)<=16 and len(set(users))==len(users)
for name in users:
    assert 0<len(name)<=128 and not any(ord(ch)<32 or ord(ch)==127 for ch in name)
    assert pwd.getpwnam(name).pw_uid!=0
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
endpoint,vmid,root,desktop=sys.argv[1:]
users=[] if desktop in ("","none") else [x.strip() for x in desktop.split(",")]
print(json.dumps({"endpoint":endpoint,"vmid":vmid,"mount_root":root,"desktop_users":users}))
PY
printf '%s\n' "$token" >"$tmp/token"; unset token
mv -T "$tmp/config.json" /etc/pveshare-guest-agent/config.json
mv -T "$tmp/token" /etc/pveshare-guest-agent/token
install -o root -g root -m 0755 agent.py /usr/local/sbin/pveshare-guest-agent
for f in pveshare-guest-agent.{service,timer}; do install -o root -g root -m 0644 "$f" "/etc/systemd/system/$f"; done
systemctl daemon-reload
systemctl enable --now pveshare-guest-agent.timer
systemctl start --no-block pveshare-guest-agent.service
echo 'Installed. Check: systemctl status pveshare-guest-agent.timer; sudo /usr/local/sbin/pveshare-guest-agent status'
