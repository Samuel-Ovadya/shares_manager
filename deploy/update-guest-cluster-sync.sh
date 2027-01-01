#!/usr/bin/env bash
# WebApp-only upgrade from the reviewed share-permissions deployment.
set -Eeuo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
[[ $EUID == 0 && -t 0 && $# == 1 && $1 =~ ^[1-9][0-9]{2,8}$ ]] || {
  echo 'Usage: bash deploy/update-guest-cluster-sync.sh CTID (interactive Proxmox root)' >&2; exit 2;
}
ct=$1
sha256sum --quiet -c deploy/SHA256SUMS
check(){ timeout 30s pct "$@"; }
sha(){ sha256sum "$1" | cut -d ' ' -f1; }
dashboard=/opt/pveshare-web/dashboard
files=(server.mjs paired-registry.mjs write-client.mjs)
old=(f9e4fa3c297eceaf4c8c51b28de44dbf4f88ba4012788b97e28789d831ab91a2 0ae6d6044264ad9b9dbe261148be8748354a50d16b9c4558ae4a3ee1cceb1c31 b6e845dd46afc6351d81f26ade9456ab3fc04c02e1e1dcdb13bf051d9ed44697)
conf=$(check config "$ct")
grep -qx 'tags: pveshare-web-bootstrap' <<<"$conf"
grep -qx 'hostname: pveshare-web' <<<"$conf"
grep -qx 'unprivileged: 1' <<<"$conf"
[[ $(check status "$ct") == 'status: running' ]]
check exec "$ct" -- rc-service pveshare-web status
declare -a installed new
for i in "${!files[@]}"; do
  f=${files[i]}
  new[i]=$(sha "webapp/$f")
  check exec "$ct" -- sh -ec '
    for d in /opt/pveshare-web /opt/pveshare-web/dashboard; do
      test -d "$d" && test ! -L "$d" && test "$(stat -c %u "$d")" = 0
    done
    test -f "$1" && test ! -L "$1" && test "$(stat -c "%u:%a" "$1")" = 0:644
    test ! -e "$1.new" && test ! -L "$1.new"
  ' sh "$dashboard/$f"
  installed[i]=$(check exec "$ct" -- sha256sum "$dashboard/$f" | cut -d ' ' -f1)
  [[ ${installed[i]} == "${old[i]}" || ${installed[i]} == "${new[i]}" ]] || {
    echo "Unrecognized installed file: $dashboard/$f; complete earlier updates or inspect local changes." >&2; exit 1;
  }
done
probe(){
  timeout 90s pct exec "$ct" -- sh -ec '
    n=0
    while [ "$n" -lt 15 ]; do
      if wget -T 3 -qO /dev/null http://127.0.0.1:8080/api/v1/health &&
         [ "$(wget -T 3 -qO- http://127.0.0.1:8081/api/v1/health)" = "{\"ok\":true}" ]; then exit 0; fi
      n=$((n+1)); sleep 1
    done
    exit 1
  '
}
if [[ "${installed[*]}" == "${new[*]}" ]]; then
  probe
  echo 'Guest synchronization update already installed; both health endpoints verified.'
  exit 0
fi
echo 'Pause browser and enrollment operations. Only the WebApp process restarts; no guests, mounts, tokens, policies or catalog records change.'
read -rp 'Type UPDATE: ' answer
[[ $answer == UPDATE ]] || exit 1
backup=$(mktemp -d /root/pveshare-cluster-sync.XXXXXX)
echo "Private backup: $backup"
trap 'echo "Update interrupted; keep management paused and inspect service/staged files and backup: $backup" >&2' ERR
for i in "${!files[@]}"; do
  f=${files[i]}
  check pull "$ct" "$dashboard/$f" "$backup/$f"
  [[ $(sha "$backup/$f") == "${installed[i]}" ]]
  check push "$ct" "webapp/$f" "$dashboard/$f.new" --perms 0644
  check exec "$ct" -- sh -ec '
    test -f "$1.new" && test ! -L "$1.new"
    chown root:root "$1.new"; chmod 644 "$1.new"
    test "$(sha256sum "$1.new" | cut -d " " -f1)" = "$2"
    node --input-type=module --check < "$1.new"
  ' sh "$dashboard/$f" "${new[i]}"
done
check exec "$ct" -- rc-service pveshare-web stop
for i in "${!files[@]}"; do
  f=${files[i]}
  check exec "$ct" -- sh -ec '
    test "$(sha256sum "$1" | cut -d " " -f1)" = "$2"
    mv -f "$1.new" "$1"
    test "$(sha256sum "$1" | cut -d " " -f1)" = "$3"
  ' sh "$dashboard/$f" "${installed[i]}" "${new[i]}"
done
check exec "$ct" -- rc-service pveshare-web start
probe
echo 'Both health endpoints verified. Resume management; guest synchronization is independent of dashboard inventory.'
