#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
die(){ echo "STOP: $*" >&2; exit 1; }
[[ $EUID == 0 && -t 0 && $(hostname -s) == myEnv ]] || die 'Run interactively on myEnv.'
src=/root/pveshare-stage-src.IoCGgQ
sid=249f84d86d064323ba56d364dc6e64d0
a102=c6aa21e100d343b68a6d506c85229ab0
a110=c72a9fafd1fc4955a1c2be0857f00ea6
mapping=sm39176dce7a93
mp=/mnt/nas/work-$sid
[[ -L /usr/local/sbin/pveshare && $(readlink -f /usr/local/sbin/pveshare) == /root/pve_share_manager.sh ]] || die 'Unexpected CLI.'
(cd "$src"; sha256sum -c deploy/SHA256SUMS >/dev/null)
(cd "$src/v2"; python3 -B - <<'PY'
import config_manager as cm
import operation_queue as q
assert cm.check_standalone()=="myEnv"
with cm.local_writer_lock(q.LOCK):
    r=q.Store(q.DIRECTORY,"myEnv",cm.check_standalone,
              lambda:cm.list_definitions(cm.DEFAULT_DIRECTORY)).list()
    assert not r["errors"],r["errors"]
    assert all(x["state"]["status"] not in ("queued","running","uncertain") for x in r["operations"])
print("PASS: standalone scope and terminal queue")
PY
)
[[ $(qm status 102) == 'status: stopped' && $(qm status 110) == 'status: stopped' &&
   $(pct status 111) == 'status: stopped' && $(pct status 112) == 'status: running' ]] || die 'Guest state changed.'
qm config 102 | grep -Fx 'name: ParrotOs' >/dev/null
qm config 110 | grep -Fx 'name: pveshare-cluster-test' >/dev/null
pct config 111 | grep -Fx 'hostname: pveshare-test' >/dev/null
pct config 112 | grep -Fx 'hostname: pveshare-web' >/dev/null
pct config 112 | grep -Fx 'tags: pveshare-web-bootstrap' >/dev/null
qm config 102 | grep -E '^virtiofs0: .*sm39176dce7a93(,|$)' >/dev/null
pveshare status --json | python3 -c '
import json,sys
d=json.load(sys.stdin)
assert d["ok"] and not d["errors"] and d["node"]=="myEnv"
s=d["shares"]; a={x["id"]:x for x in d["attachments"]}
assert len(s)==1 and s[0]["id"]==sys.argv[1] and s[0]["mount_state"]=="matching"
assert set(a)=={sys.argv[2],sys.argv[3]}
assert a[sys.argv[2]]["vmid"]=="102" and a[sys.argv[2]]["dirid"]==sys.argv[4] and a[sys.argv[2]]["mapping_matches"] is True
assert a[sys.argv[3]]["vmid"]=="110" and a[sys.argv[3]]["configured"] is False
assert all(x["share_id"]==sys.argv[1] and x["ownership"]=="local" and x["type"]=="vm" for x in a.values())
' "$sid" "$a102" "$a110" "$mapping"
pvesh get /cluster/mapping/dir --output-format json | python3 -c '
import json,sys
d=json.load(sys.stdin)
matches=[r for r in d if r["id"]==sys.argv[1]]
assert len(matches)==1 and matches[0]["map"]==["node=myEnv,path="+sys.argv[2]]
' "$mapping" "$mp"
# Ensure no other guest references the specific mapping or host path.
while IFS= read -r -d '' f; do
  [[ $f == /etc/pve/nodes/myEnv/qemu-server/102.conf ]] && continue
  if grep -Fq -e "$mapping" -e "$mp" "$f"; then die "Unexpected guest dependency: $f"; fi
done < <(find /etc/pve/nodes -type f -name '*.conf' -print0)
echo 'Will remove the work virtiofs attachment from VM 102, NOT the VM itself.'
echo 'Will unmount work and remove its local registration and credentials (no NAS data deletion).'
echo 'Will destroy CT 111, CT 112 and VM 110, including their local disks.'
echo 'Old files will be retained only in a root-only archive directory.'
read -rp 'Type DECOMMISSION WORK: ' ans
[[ $ans == 'DECOMMISSION WORK' ]] || exit 1
read -rp 'Type DESTROY 110 111 112: ' ans
[[ $ans == 'DESTROY 110 111 112' ]] || exit 1
backup=$(mktemp -d /root/sharemanager-retired.XXXXXX)
echo "Backup: $backup"
trap 'echo "Cleanup stopped; inspect state and backup $backup before continuing." >&2' ERR
tar --numeric-owner -C / -cf "$backup/pre-cleanup.tar" \
  etc/share_manager etc/pve/share-manager etc/pveshare-api \
  etc/systemd/system/share-manager@"$sid".service \
  etc/pve/nodes/myEnv/qemu-server/102.conf etc/pve/mapping/directory.cfg
tar -tf "$backup/pre-cleanup.tar" >/dev/null
for unit in pveshare-api.service pveshare-api-broker.socket pveshare-queue-worker.service pveshare-watcher.service; do
  systemctl stop "$unit"
done
if systemctl list-units --state=running --no-legend 'pveshare-api-broker@*' | grep -q .; then die 'Broker still running.'; fi
[[ $(qm status 102) == 'status: stopped' && $(qm status 110) == 'status: stopped' ]] || die 'VM state changed.'
pveshare remove-attachment "$a102" </dev/null
pveshare remove-attachment "$a110" </dev/null
if qm config 102 | grep -Fq "$mapping"; then die 'Mapping remains on VM 102.'; fi
pvesh get /cluster/mapping/dir --output-format json | python3 -c 'import json,sys; assert not any(x["id"]==sys.argv[1] for x in json.load(sys.stdin))' "$mapping"
# Normal unmount only. Never kill processes or use lazy/force.
if mountpoint -q "$mp"; then umount -- "$mp"; fi
pveshare remove "$sid" --yes </dev/null
if mountpoint -q "$mp"; then die 'Mount remains.'; fi
rmdir -- "$mp" 2>/dev/null || true
# Existing guarded removal validates terminal queue and archives permanent paths.
bash "$src/deploy/cleanup.sh" --apply
# Delete exact confirmed test guests only. No force or broad ID range.
pct shutdown 112 --timeout 60
[[ $(pct status 112) == 'status: stopped' ]] || die 'CT112 did not stop.'
pct config 112 | grep -Fx 'hostname: pveshare-web' >/dev/null
pct destroy 112
pct config 111 | grep -Fx 'hostname: pveshare-test' >/dev/null
[[ $(pct status 111) == 'status: stopped' ]] || die 'CT111 started.'
pct destroy 111
qm config 110 | grep -Fx 'name: pveshare-cluster-test' >/dev/null
[[ $(qm status 110) == 'status: stopped' ]] || die 'VM110 started.'
qm destroy 110
# Exact inventory allowlist. Move, don't recursively delete development files.
assets=(
 /root/pveshare-api-live.DwNjlT /root/pveshare-api-live.ZJmkZA
 /root/pveshare-attachment-preview.LXQQOp
 /root/pveshare-attachments-live.EI6wG2 /root/pveshare-attachments-live.LEyIsi
 /root/pveshare-attachments-live.PM2pBp /root/pveshare-attachments-live.uzoepb
 /root/pveshare-client-pilot.jPgehf /root/pveshare-dashboard.Omfp90
 /root/pveshare-final.ZNOqv5 /root/pveshare-http.9IARjT
 /root/pveshare-http-install.4snqXC /root/pveshare-live.9e5AXY /root/pveshare-live.HTRmKE
 /root/pveshare-reconcile-test.U1hJs8 /root/pveshare-service.AeOxyz
 /root/pveshare-stage-src.IoCGgQ /root/pveshare-startup-live.GDONbN
 /root/pveshare-watcher /root/pveshare-worker-backup.wjPrcL
 /root/install-webapp-lxc.sh /root/live-node-api.sh
 /root/pveshare-attachment-test.sh /root/pveshare-client-pilot.zip /root/pveshare-client-pilot.zip.b64
 /root/pveshare-cluster.sh /root/pveshare-config.py
 /root/pveshare-dashboard.zip /root/pveshare-dashboard.zip.b64
 /root/pveshare-http-connect.zip /root/pveshare-http-connect.zip.b64
 /root/pveshare-live-test.sh /root/pve_share_manager.backup.dmqZVf
 /root/pve_share_manager.sh /root/pve_share_manager.sh.backup-20261220-122127
 /root/pve_share_manager.sh.backup.PwPCIy /root/pveshare-startup-test.sh
 /root/__pycache__/pveshare-config.py.cpython-313.pyc /tmp/watcher-expected.py
 /run/pveshare-watcher /run/lock/share-manager
)
cd /root
for p in "${assets[@]}"; do
  [[ -e $p || -L $p ]] || continue
  if findmnt -rn -o TARGET | awk -v p="$p" '$1==p || index($1,p"/")==1{found=1} END{exit !found}'; then die "Mount at/under $p"; fi
  mkdir -p "$backup/retired$(dirname "$p")"
  mv -- "$p" "$backup/retired$p"
done
echo '========== FINAL VALIDATION =========='
pct list
qm list
qm config 102 | grep -Fx 'name: ParrotOs'
systemctl list-unit-files 'pveshare*' 'share-manager*' 'share-attachment*' --no-pager
for p in /opt/pveshare-api /opt/pveshare-watcher /etc/pveshare-api /etc/share_manager /etc/pve/share-manager /usr/local/sbin/pveshare /run/pveshare-api; do
 [[ ! -e $p && ! -L $p ]] || die "Remaining installation path: $p"
done
if getent passwd pveshare-api >/dev/null || getent group pveshare-api >/dev/null; then die 'Project identity remains.'; fi
echo "PASS: old deployment removed; retained root-only recovery evidence: $backup"
