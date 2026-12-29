#!/usr/bin/env bash
# Explicitly enable the new guest-only listener on an existing standalone WebApp.
set -Eeuo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
[[ $EUID == 0 && $# == 2 && $1 =~ ^[1-9][0-9]{2,8}$ ]] || {
  echo 'Usage: bash deploy/update-guest-agent.sh CTID https://agent.example.internal' >&2; exit 2;
}
ct=$1 endpoint=$2
sha256sum -c deploy/SHA256SUMS
python3 - "$endpoint" <<'PY'
import sys,re
from urllib.parse import urlsplit
u=urlsplit(sys.argv[1])
assert u.scheme=="https" and u.hostname and not u.username and not u.password and not u.path and not u.query and not u.fragment
assert not any(c.isspace() for c in sys.argv[1])
assert sys.argv[1]=="https://"+u.netloc
assert re.fullmatch(r"[a-z0-9][a-z0-9.-]*(?::[1-9][0-9]{0,4})?",u.netloc)
assert u.port is None or (1<=u.port<=65535 and u.port!=443)
PY
printf '%s\n' 'Configure Traefik with a dedicated HTTPS router to the WebApp CT port 8081. Do not route agent traffic to port 8080 or the node API.' 'Restrict direct access to both ports; preserve management reverse-proxy authentication.' 'No guests will be shut down or modified by this update.'
read -rp 'Type ENABLE to install and enable the guest agent API: ' answer
[[ $answer == ENABLE ]] || exit 1
# Existing updater checks exact CT identity, standalone mode, idle queue, backups.
bash deploy/update-attachment-placement.sh "$ct"
conf=/etc/pveshare-web/guest-agent.json
tmp=$(mktemp -d /root/pveshare-guest-agent.XXXXXX)
trap 'echo "Guest agent update interrupted; config evidence retained: $tmp" >&2' ERR
python3 - "$endpoint" > "$tmp/guest-agent.json" <<'PY'
import sys,json
print(json.dumps({"enabled":True,"endpoint":sys.argv[1]},separators=(",",":")))
PY
pct exec "$ct" -- test ! -L "$conf"
if pct exec "$ct" -- test -e "$conf"; then
  pct pull "$ct" "$conf" "$tmp/previous.json"
  cmp -s "$tmp/guest-agent.json" "$tmp/previous.json" || { echo "Existing guest-agent config differs; inspect $tmp/previous.json before changing endpoint." >&2; exit 1; }
fi
pct exec "$ct" -- sh -ec 'test ! -L "$1" && test ! -e "$1.new" && test ! -L "$1.new"' sh "$conf"
pct exec "$ct" -- rc-service pveshare-web stop
pct push "$ct" "$tmp/guest-agent.json" "$conf.new" --perms 0640
pct exec "$ct" -- sh -ec 'chown root:pveshare-web "$1.new"; mv "$1.new" "$1"; rc-service pveshare-web start' sh "$conf"
sleep 2
pct exec "$ct" -- rc-service pveshare-web status
health=$(pct exec "$ct" -- wget -qO- http://127.0.0.1:8080/api/v1/health)
printf "%s\n" "$health"
[[ $health == *'"guest_agent_enabled":true'* ]] || { echo "Guest agent enablement not confirmed." >&2; exit 1; }
echo
echo "Guest agent enabled. Route $endpoint to the CT port 8081. Direct listener must remain private."
