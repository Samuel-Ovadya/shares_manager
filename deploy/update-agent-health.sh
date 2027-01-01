#!/usr/bin/env bash
# Update only the machine listener module on an existing guest-identity deployment.
set -Eeuo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
[[ $EUID == 0 && -t 0 && $# == 1 && $1 =~ ^[1-9][0-9]{2,8}$ ]] || {
  echo 'Usage: bash deploy/update-agent-health.sh CTID (interactive Proxmox root)' >&2; exit 2;
}
ct=$1
sha256sum --quiet -c deploy/SHA256SUMS
check(){ timeout 30s pct "$@"; }
conf=$(check config "$ct")
grep -qx 'tags: pveshare-web-bootstrap' <<<"$conf"
grep -qx 'hostname: pveshare-web' <<<"$conf"
grep -qx 'unprivileged: 1' <<<"$conf"
[[ $(check status "$ct") == 'status: running' ]]
target=/opt/pveshare-web/dashboard/guest-agents.mjs
previous=f5989402d8aa1cf70ccc26ab84179031784b53eac51ed7c1793d6da65fc790dd
hash=$(sha256sum webapp/guest-agents.mjs); hash=${hash%% *}
check exec "$ct" -- sh -ec '
  for d in /opt/pveshare-web /opt/pveshare-web/dashboard; do
    test -d "$d" && test ! -L "$d" && test "$(stat -c %u "$d")" = 0
  done
  test -f "$1" && test ! -L "$1" && test "$(stat -c "%u:%a" "$1")" = 0:644
  test ! -e "$1.new" && test ! -L "$1.new"
' sh "$target"
installed=$(check exec "$ct" -- sha256sum "$target"); installed=${installed%% *}
[[ $installed == "$previous" || $installed == "$hash" ]] || {
  echo 'Unrecognized installed machine listener; apply the reviewed guest-identity upgrade first or inspect local changes.' >&2; exit 1;
}
check exec "$ct" -- rc-service pveshare-web status
probe(){
  timeout 90s pct exec "$ct" -- sh -ec '
    n=0
    while [ "$n" -lt 10 ]; do
      if wget -T 3 -qO /dev/null http://127.0.0.1:8080/api/v1/health &&
         [ "$(wget -T 3 -qO- http://127.0.0.1:8081/api/v1/health)" = "{\"ok\":true}" ]; then exit 0; fi
      n=$((n+1)); sleep 1
    done
    exit 1
  '
}
if [[ $installed == "$hash" ]]; then
  probe
  echo 'Agent health already installed and verified.'
  exit 0
fi
echo 'Pause browser operations and enrollment requests. Only the WebApp process restarts; guests, shares, tokens and policies are unchanged.'
read -rp 'Type UPDATE: ' answer
[[ $answer == UPDATE ]] || exit 1
backup=$(mktemp -d /root/pveshare-agent-health.XXXXXX)
echo "Private backup: $backup"
trap 'echo "Update interrupted; keep management paused and inspect service and backup: $backup" >&2' ERR
check pull "$ct" "$target" "$backup/guest-agents.mjs"
[[ $(sha256sum "$backup/guest-agents.mjs" | cut -d " " -f1) == "$previous" ]]
check push "$ct" webapp/guest-agents.mjs "$target.new" --perms 0644
check exec "$ct" -- sh -ec '
  test -f "$1.new" && test ! -L "$1.new"
  chown root:root "$1.new"; chmod 644 "$1.new"
  test "$(sha256sum "$1.new" | cut -d " " -f1)" = "$2"
' sh "$target" "$hash"
check exec "$ct" -- rc-service pveshare-web stop
check exec "$ct" -- sh -ec 'node --input-type=module --check < "$1.new"; mv -f "$1.new" "$1"' sh "$target"
check exec "$ct" -- rc-service pveshare-web start
probe
echo 'Both WebApp and machine health endpoints verified. Resume management.'
