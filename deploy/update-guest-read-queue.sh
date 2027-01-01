#!/usr/bin/env bash
# Paired node read-lane and WebApp queue upgrade; no guest/mount changes.
set -Eeuo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
[[ $EUID == 0 && -t 0 ]] || { echo 'Run interactively as Proxmox root.' >&2; exit 1; }
mode=both
case "${1:-}" in
  --node-only) [[ $# == 1 ]]; mode=node; ct= ;;
  --web-only) [[ $# == 2 && $2 =~ ^[1-9][0-9]{2,8}$ ]]; mode=web; ct=$2 ;;
  *) [[ $# == 1 && $1 =~ ^[1-9][0-9]{2,8}$ ]] || { echo 'Usage: update-guest-read-queue.sh CTID | --node-only | --web-only CTID'; exit 2; }; ct=$1 ;;
esac
sha256sum --quiet -c deploy/SHA256SUMS
source deploy/unit-preflight.sh
host=/opt/pveshare-api
dashboard=/opt/pveshare-web/dashboard
host_files=(node_api_http.py web_write_broker.py)
web_files=(guest-agents.mjs write-client.mjs public/app.js)
host_old=(b304befb1629f7fd10bb71e745198fca06e1e2b175aaf53158e60922beae96d2 68e7af79125a56b0b6fadd3587de90b3edc55aebd62bef2b7688788ee4de33b8)
web_old=(fb050e6bf1a861f732839d2f78afbbad1b1698e5711d914f1239fbf44c4f4b6e 4dfcfc367f4fc060c585ac947a96636df03d4c8ed89de5272566397fbcaf2243 834c20a3fa5d9339a7e6611f90bb41518abad9610a39b4edcf2c42611a755a04)
units=(pveshare-guest-reader.socket pveshare-guest-reader@.service)
sha(){ sha256sum "$1" | cut -d ' ' -f1; }
check(){ timeout 30s pct "$@"; }
recognized(){ [[ $1 == "$2" || $1 == "$3" ]] || { echo "Unrecognized installed file: $4; review local changes first." >&2; exit 1; }; }
if [[ $mode != web ]]; then
  [[ -d $host && ! -L $host && $(stat -c '%u:%a' "$host") == 0:755 ]]
  [[ $(systemctl show pveshare-api.service -p ExecStart --value) == *"--identity-dir"* ]]
  if [[ $mode == both ]]; then
    python3 -I -B -c 'import sys;sys.path.insert(0,"/opt/pveshare-api");import config_manager as c;print("Standalone node:",c.check_standalone())'
  fi
  for i in "${!host_files[@]}"; do
    f=${host_files[i]}
    [[ -f $host/$f && ! -L $host/$f && $(stat -c '%u:%a' "$host/$f") == 0:644 ]]
    recognized "$(sha "$host/$f")" "${host_old[i]}" "$(sha "v2/$f")" "$host/$f"
  done
  for u in "${units[@]}"; do
    target=/etc/systemd/system/$u
    [[ ! -e $target.d && ! -L $target.d ]]
    if [[ -e $target || -L $target ]]; then
      [[ -f $target && ! -L $target && $(stat -c '%u:%a' "$target") == 0:644 ]]
      cmp -s "$target" "v2/systemd/$u"
    else
      absent_unit "$u"
    fi
  done
fi
if [[ $mode != node ]]; then
  conf=$(check config "$ct")
  grep -qx 'tags: pveshare-web-bootstrap' <<<"$conf"
  grep -qx 'hostname: pveshare-web' <<<"$conf"
  grep -qx 'unprivileged: 1' <<<"$conf"
  [[ $(check status "$ct") == 'status: running' ]]
  check exec "$ct" -- sh -ec '
    for d in /opt/pveshare-web /opt/pveshare-web/dashboard /opt/pveshare-web/dashboard/public; do
      test -d "$d" && test ! -L "$d" && test "$(stat -c %u "$d")" = 0
    done
    for f in "$@"; do
      test -f "$f" && test ! -L "$f" && test "$(stat -c "%u:%a" "$f")" = 0:644
    done
    test "$(cat /etc/pveshare-web/admin-auth.enabled)" = 1
  ' sh "${web_files[@]/#/$dashboard/}" "$dashboard/guest-agent.tar.gz"
  check exec "$ct" -- cat /etc/pveshare-web/nodes.json | python3 -I -c 'import sys,json;d=json.load(sys.stdin);assert d.get("transport")=="paired-https" and d.get("enable_writes") is True'
  for i in "${!web_files[@]}"; do
    f=${web_files[i]}
    installed=$(check exec "$ct" -- sha256sum "$dashboard/$f"); installed=${installed%% *}
    recognized "$installed" "${web_old[i]}" "$(sha "webapp/$f")" "$dashboard/$f"
  done
fi
echo 'Pause management, enrollment and native guest/mount/migration changes. No guests, mounts, tokens or policies will be changed.'
echo 'Cluster: stop the WebApp first, use --node-only on every node, then --web-only CTID. Do not mix old and new readers.'
read -rp 'Type UPDATE: ' answer
[[ $answer == UPDATE ]] || exit 1
backup=$(mktemp -d /root/pveshare-guest-read-queue.XXXXXX)
mkdir -p "$backup/node" "$backup/web/public" "$backup/units"
echo "Private backup: $backup"
trap 'echo "Update interrupted. Keep management paused; inspect services and backup: $backup" >&2' ERR
if [[ $mode != node ]]; then
  if check exec "$ct" -- rc-service pveshare-web status >/dev/null; then check exec "$ct" -- rc-service pveshare-web stop; fi
  for f in "${web_files[@]}" guest-agent.tar.gz; do check pull "$ct" "$dashboard/$f" "$backup/web/$f"; done
  bash deploy/build-guest-agent-bundle.sh "$backup/new-agent.tar.gz"
fi
if [[ $mode != web ]]; then
  systemctl stop pveshare-api.service
  if systemctl is-active --quiet pveshare-guest-reader.socket; then systemctl stop pveshare-guest-reader.socket; fi
  [[ -z $(systemctl list-units --no-legend --plain --state=activating,active,deactivating 'pveshare-write-broker@*.service' 'pveshare-guest-reader@*.service') ]] || {
    echo 'Broker still active; allow it to finish before retrying. No active operation was replayed.' >&2; exit 1;
  }
  for f in "${host_files[@]}"; do
    cp -p "$host/$f" "$backup/node/$f"
    temp=$(mktemp "$host/.$f.XXXXXX")
    install -o root -g root -m 0644 "v2/$f" "$temp"
    mv -T -- "$temp" "$host/$f"
  done
  for u in "${units[@]}"; do
    target=/etc/systemd/system/$u
    if [[ -e $target ]]; then cp -p "$target" "$backup/units/$u"; fi
    install -o root -g root -m 0644 "v2/systemd/$u" "$target"
  done
  python3 -I -B -c 'import sys;sys.path.insert(0,"/opt/pveshare-api");import web_write_broker,node_api_http'
  systemctl daemon-reload
  systemctl enable --now pveshare-guest-reader.socket
  systemctl start pveshare-api.service
  for u in pveshare-api.service pveshare-guest-reader.socket; do systemctl is-active --quiet "$u"; done
fi
if [[ $mode != node ]]; then
  for f in "${web_files[@]}"; do
    check push "$ct" "webapp/$f" "$dashboard/$f" --perms 0644
    check exec "$ct" -- chown root:root "$dashboard/$f"
  done
  check push "$ct" "$backup/new-agent.tar.gz" "$dashboard/guest-agent.tar.gz" --perms 0644
  check exec "$ct" -- chown root:root "$dashboard/guest-agent.tar.gz"
  check exec "$ct" -- rc-service pveshare-web start
  timeout 90s pct exec "$ct" -- sh -ec '
    n=0
    while [ "$n" -lt 15 ]; do
      if wget -T 3 -qO /dev/null http://127.0.0.1:8080/api/v1/health &&
         [ "$(wget -T 3 -qO- http://127.0.0.1:8081/api/v1/health)" = "{\"ok\":true}" ]; then exit 0; fi
      n=$((n+1)); sleep 1
    done
    exit 1
  '
  echo 'Both health endpoints verified. Test existing guest policy and synchronization; update guest agent code separately.'
else
  echo 'Node reader installed and enabled. Keep the WebApp stopped until every node is updated.'
fi
