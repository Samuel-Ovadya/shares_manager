#!/usr/bin/env bash
# Install/update optional password-only browser authentication on an existing WebApp CT.
# Does not alter node, guest, queue, mount, registry or Traefik configuration.
set -Eeuo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
[[ $EUID == 0 && $# -ge 1 && $# -le 2 && $1 =~ ^[1-9][0-9]{2,8}$ && (${2:-} == '' || ${2:-} == --reset-password) ]] || {
  echo 'Usage: bash deploy/update-web-admin-auth.sh CTID [--reset-password]' >&2; exit 2;
}
ct=$1; reset=${2:-}
echo '[1/4] Verifying repository and container identity...'
sha256sum --quiet -c deploy/SHA256SUMS
conf=$(timeout 15s pct config "$ct")
grep -qx 'tags: pveshare-web-bootstrap' <<<"$conf"
grep -qx 'hostname: pveshare-web' <<<"$conf"
grep -qx 'unprivileged: 1' <<<"$conf"
[[ $(timeout 15s pct status "$ct") == 'status: running' ]]
dashboard=/opt/pveshare-web/dashboard
marker=/etc/pveshare-web/admin-auth.enabled
state=/var/lib/pveshare-web/admin-password.json
files=(server.mjs public/index.html public/app.js public/style.css)
check(){
  local rc=0
  timeout 15s pct "$@" || rc=$?
  if [[ $rc == 124 ]]; then echo 'Container preflight timed out; no update started.' >&2; fi
  return "$rc"
}
echo '[2/4] Checking container files and ownership...'
check exec "$ct" -- sh -ec '
  for d in /opt/pveshare-web/dashboard /opt/pveshare-web/dashboard/public /etc/pveshare-web; do
    test -d "$d" && test ! -L "$d" && test "$(stat -c %u "$d")" = 0
  done
  test ! -L /var/lib/pveshare-web
  test "$(stat -c "%u:%a" /var/lib/pveshare-web)" = "$(id -u pveshare-web):700"
  for f in "$@"; do test -f "$f" && test ! -L "$f" && test "$(stat -c %u "$f")" = 0; done
' sh "${files[@]/#/$dashboard/}"
echo '[3/4] Checking browser origins on Proxmox (no extra Node.js process in CT)...'
check exec "$ct" -- cat /etc/pveshare-web/nodes.json | python3 -I -c '
import json,sys
from urllib.parse import urlsplit
c=json.load(sys.stdin)
a=c.get("write_origins",[c.get("write_origin")])
if not isinstance(a,list) or not 1<=len(a)<=8:
    raise SystemExit("Invalid browser origins.")
for x in a:
    if not isinstance(x,str): raise SystemExit("Invalid browser origin.")
    u=urlsplit(x)
    if u.scheme not in ("http","https") or not u.hostname or u.username is not None or u.password is not None or u.path or u.query or u.fragment or x!=u.scheme+"://"+u.netloc:
        raise SystemExit("Invalid browser origin.")
    if u.port is not None and not 1<=u.port<=65535: raise SystemExit("Invalid browser port.")
    if u.port==({"http":80,"https":443}[u.scheme]): raise SystemExit("Remove default port from browser origin.")
'
echo '[4/4] Checking existing password state and service...'
enabled=no
if check exec "$ct" -- test -e "$marker"; then
  check exec "$ct" -- sh -ec 'test ! -L "$1" && test "$(stat -c "%u:%a" "$1")" = 0:644 && test "$(cat "$1")" = 1; test -f "$2" && test ! -L "$2" && test "$(stat -c "%u:%a" "$2")" = "$(id -u pveshare-web):600"' sh "$marker" "$state"
  enabled=yes
  if [[ $reset != --reset-password ]]; then
    check exec "$ct" -- cat "$state" | python3 -I -c 'import json,sys; d=json.load(sys.stdin); sys.exit(0 if d.get("schema_version")==2 else 1)' || {
      echo 'Existing verifier is not the low-memory format. Re-run with --reset-password.' >&2; exit 1;
    }
  fi
else
  rc=$?
  [[ $rc == 1 ]] || { echo 'Unable to inspect the password marker; no update started.' >&2; exit "$rc"; }
  check exec "$ct" -- sh -ec 'test ! -L "$1" && test ! -e "$2" && test ! -L "$2"' sh "$marker" "$state"
fi
check exec "$ct" -- sh -ec 'for f in "$@"; do test ! -e "$f.new" && test ! -L "$f.new"; done' sh "$marker" "$state" "${files[@]/#/$dashboard/}"
check exec "$ct" -- rc-service pveshare-web status
echo 'Pause management activity, including in-flight WebApp writes. Only the WebApp service will restart; node services and guest mounts are not modified.'
echo 'Direct HTTP transmits passwords and session cookies without encryption; prefer the existing Traefik HTTPS URL.'
read -rp 'Type UPDATE to proceed: ' confirm
[[ $confirm == UPDATE ]] || exit 1
tmp=$(mktemp -d /root/pveshare-admin-setup.XXXXXX)
trap 'rm -rf -- "$tmp"' EXIT
if [[ $enabled == no || $reset == --reset-password ]]; then
  [[ -t 0 ]] || { echo 'Use an interactive terminal for password setup.' >&2; exit 1; }
  python3 -I - "$tmp/password.json" <<'PY'
import getpass, hashlib, json, pathlib, secrets, sys
p=getpass.getpass("New WebApp administrator password: ")
q=getpass.getpass("Confirm password: ")
if p!=q or not 12<=len(p.encode("utf-8"))<=256 or "\0" in p:
    raise SystemExit("Passwords must match and contain 12 to 256 UTF-8 bytes.")
salt=secrets.token_bytes(16)
key=hashlib.pbkdf2_hmac("sha256",p.encode("utf-8"),salt,600000,dklen=32)
pathlib.Path(sys.argv[1]).write_text(json.dumps({"schema_version":2,"salt":salt.hex(),"hash":key.hex()})+"\n")
PY
fi
printf '1\n' > "$tmp/enabled"
backup=$(mktemp -d /root/pveshare-admin-backup.XXXXXX)
mkdir -p "$backup/public"
echo "Private recovery backup: $backup"
trap 'echo "Update interrupted; keep management ingress paused. Recovery backup: $backup" >&2' ERR
pct exec "$ct" -- rc-service pveshare-web stop
for f in "${files[@]}"; do pct pull "$ct" "$dashboard/$f" "$backup/$f"; done
if [[ $enabled == yes ]]; then
  pct pull "$ct" "$marker" "$backup/admin-auth.enabled"
  pct pull "$ct" "$state" "$backup/admin-password.json"
  chmod 600 "$backup/admin-password.json"
fi
for f in "${files[@]}"; do
  pct push "$ct" "webapp/$f" "$dashboard/$f.new" --perms 0644
  pct exec "$ct" -- sh -ec 'chown root:root "$1.new"; chmod 644 "$1.new"; mv -f "$1.new" "$1"' sh "$dashboard/$f"
done
if [[ $enabled == no ]]; then
  pct push "$ct" "$tmp/enabled" "$marker.new" --perms 0644
  pct exec "$ct" -- sh -ec 'chown root:root "$1.new"; chmod 644 "$1.new"; mv -f "$1.new" "$1"' sh "$marker"
fi
if [[ -f $tmp/password.json ]]; then
  pct push "$ct" "$tmp/password.json" "$state.new" --perms 0600
  pct exec "$ct" -- sh -ec 'chown pveshare-web:pveshare-web "$1.new"; chmod 600 "$1.new"; mv -f "$1.new" "$1"' sh "$state"
fi
pct exec "$ct" -- rc-service pveshare-web start
echo 'Admin password gate installed. Open the usual WebApp URL and sign in. Existing browser sessions are invalidated by the restart.'
