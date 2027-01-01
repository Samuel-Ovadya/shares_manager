#!/usr/bin/env bash
# Share permission and safe mount-path upgrade; no guest/mount changes.
set -Eeuo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
[[ $EUID == 0 && -t 0 ]] || { echo 'Run interactively as Proxmox root.' >&2; exit 1; }
mode=both
case "${1:-}" in
  --node-only) [[ $# == 1 ]]; mode=node; ct= ;;
  --web-only) [[ $# == 2 && $2 =~ ^[1-9][0-9]{2,8}$ ]]; mode=web; ct=$2 ;;
  *) [[ $# == 1 && $1 =~ ^[1-9][0-9]{2,8}$ ]] || { echo 'Usage: update-share-permissions.sh CTID | --node-only | --web-only CTID'; exit 2; }; ct=$1 ;;
esac
sha256sum --quiet -c deploy/SHA256SUMS
source deploy/unit-preflight.sh
host=/opt/pveshare-api
dashboard=/opt/pveshare-web/dashboard
host_files=(config_manager.py web_write_broker.py attachment_manager.py attachment_apply.py share_apply.py pve_share_manager.sh startup_apply.py)
web_files=(write-client.mjs public/app.js public/index.html)
host_old=(4f4887602b9a54dfac5ac8e31bd6a506c6fddd5cb26cb3655417485cabe07c04 0634e4f7867197ce99f742ec1781815851decc1f404c0ab6e2d5d2bb8c2e81c3 f208b719945ba48e93b2213604ff0142051b7677c088897d6b32e213d418306f 6d7d30188094905302dabf4b8c3e9dba1248c982034148b0a9c05fe838b613c8 38ccb64ce4edbd3014b11d971c41f441ddaedf5f32c060cf60f96501f3e423df a0d66bb0630185e11735f98e4297f3f2343e2157bc98e0334093ace20196c3c3 6871b87f3027f31fb2079a64ce6fd4b6cafb8fd628f717671e1ea0d81fea8b87)
web_old=(3a8e5ce9b526f5fe8951cb3170d71defebb6b49c547eefd5ffd02b758a60e37b 34655fd87108b5173c378826d759bf8c6e69eb9c2e597609516703a92e2e723f b53f248b269fb70ccc2f0c9f652a5565fd28cacd0fa2b2fea9832ef90abaaae9)
sha(){ sha256sum "$1" | cut -d ' ' -f1; }
check(){ timeout 30s pct "$@"; }
recognized(){ [[ $1 == "$2" || $1 == "$3" || ( $# == 5 && $1 == "$5" ) ]] || { echo "Unrecognized installed file: $4; review local changes first." >&2; exit 1; }; }
if [[ $mode != web ]]; then
  [[ -d $host && ! -L $host && $(stat -c '%u:%a' "$host") == 0:755 ]]
  [[ $(systemctl show pveshare-api.service -p ExecStart --value) == *"--identity-dir"* ]]
  if [[ $mode == both ]]; then
    python3 -I -B -c 'import sys;sys.path.insert(0,"/opt/pveshare-api");import config_manager as c;print("Standalone node:",c.check_standalone())'
  fi
  for i in "${!host_files[@]}"; do
    f=${host_files[i]}
    perm=644; [[ $f != pve_share_manager.sh ]] || perm=755
    [[ -f $host/$f && ! -L $host/$f && $(stat -c '%u:%a' "$host/$f") == 0:$perm ]]
    if [[ $f == share_apply.py ]]; then
      # Known earlier local three-mode mount override; superseded by catalog modes.
      recognized "$(sha "$host/$f")" "${host_old[i]}" "$(sha "v2/$f")" "$host/$f" 66724cc34b21e53274121105da9dd18a53aed8754d2ab2943254e1285ed33cd1
    else
      recognized "$(sha "$host/$f")" "${host_old[i]}" "$(sha "v2/$f")" "$host/$f"
    fi
  done
  for u in pveshare-api.service pveshare-guest-reader.socket pveshare-queue-worker.service; do
    systemctl is-active --quiet "$u"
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
  ' sh "${web_files[@]/#/$dashboard/}"
  check exec "$ct" -- cat /etc/pveshare-web/nodes.json | python3 -I -c 'import sys,json;d=json.load(sys.stdin);assert d.get("transport")=="paired-https" and d.get("enable_writes") is True'
  for i in "${!web_files[@]}"; do
    f=${web_files[i]}
    installed=$(check exec "$ct" -- sha256sum "$dashboard/$f"); installed=${installed%% *}
    recognized "$installed" "${web_old[i]}" "$(sha "webapp/$f")" "$dashboard/$f"
  done
fi
echo 'Pause management, enrollment and native guest/mount/migration changes. No guests, mounts, tokens or policies will be changed.'
echo 'Cluster: stop the WebApp first, use --node-only on every node, then --web-only CTID. Do not save new permissions until every node is upgraded.'
read -rp 'Type UPDATE: ' answer
[[ $answer == UPDATE ]] || exit 1
backup=$(mktemp -d /root/pveshare-share-permissions.XXXXXX)
mkdir -p "$backup/node" "$backup/web/public" "$backup/units"
echo "Private backup: $backup"
trap 'echo "Update interrupted. Keep management paused; inspect services and backup: $backup" >&2' ERR
if [[ $mode != node ]]; then
  if check exec "$ct" -- rc-service pveshare-web status >/dev/null; then check exec "$ct" -- rc-service pveshare-web stop; fi
  for f in "${web_files[@]}"; do check pull "$ct" "$dashboard/$f" "$backup/web/$f"; done
fi
idle_queue(){
  python3 -I -B - <<'PY'
import sys
sys.path.insert(0,"/opt/pveshare-api")
import cluster_catalog as cc, cluster_transaction as ct, queue_worker as qw
import attachment_manager as am, config_manager as cm
scope=cc.scope()
if scope.mode=="clustered":
    listing=ct.transact({"command":"queue-list","node":scope.node})
    records=cm.list_definitions(cm.DEFAULT_DIRECTORY)
    attachments=am.list_definitions()
else:
    with qw.production_store() as store:
        listing=store.list()
        records=store.catalog();attachments=store.attachments()
if listing["errors"] or any(r["state"]["status"] in ("queued","running","uncertain") for r in listing["operations"]):
    raise SystemExit("Queue active or uncertain; inspect before update.")
if qw.possible_registration(scope.node,records,attachments,listing["operations"]):
    raise SystemExit("Automatic registration pending; inspect before update.")
PY
}
if [[ $mode != web ]]; then
  systemctl stop pveshare-api.service
  [[ -z $(systemctl list-units --no-legend --plain --state=activating,active,deactivating 'pveshare-write-broker@*.service' 'pveshare-guest-reader@*.service' 'pveshare-api-broker@*.service') ]] || {
    echo 'Broker still active; allow it to finish before retrying. No active operation was replayed.' >&2; exit 1;
  }
  idle_queue
  systemctl stop pveshare-queue-worker.service
  idle_queue
  for f in "${host_files[@]}"; do
    cp -p "$host/$f" "$backup/node/$f"
    temp=$(mktemp "$host/.$f.XXXXXX")
    perm=0644; [[ $f != pve_share_manager.sh ]] || perm=0755
    install -o root -g root -m "$perm" "v2/$f" "$temp"
    mv -T -- "$temp" "$host/$f"
  done
  python3 -I -B -c 'import sys;sys.path.insert(0,"/opt/pveshare-api");import web_write_broker,node_api_http'
  systemctl start pveshare-api.service pveshare-queue-worker.service
  for u in pveshare-api.service pveshare-guest-reader.socket pveshare-queue-worker.service; do systemctl is-active --quiet "$u"; done
fi
if [[ $mode != node ]]; then
  for f in "${web_files[@]}"; do
    check push "$ct" "webapp/$f" "$dashboard/$f" --perms 0644
    check exec "$ct" -- chown root:root "$dashboard/$f"
  done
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
  echo 'Both health endpoints verified. Reload browser; permissions are metadata-only until next mount.'
else
  echo 'Node permission support installed. Keep the WebApp stopped until every node is updated.'
fi
