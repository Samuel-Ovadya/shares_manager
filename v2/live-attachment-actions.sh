#!/usr/bin/env bash
# Disposable stopped guest test; never mount/unmount a production share.
set -Eeuo pipefail
umask 077
[[ $EUID == 0 && $# == 1 && $1 =~ ^[0-9a-f]{40}$ && -t 0 ]] || {
    echo "Usage (interactive root): bash live-attachment-actions.sh PINNED_COMMIT"; exit 1; }
commit=$1
dest=/opt/pveshare-watcher
cli=/root/pve_share_manager.sh
worker=pveshare-queue-worker.service
observer=pveshare-watcher.service
[[ $(readlink -f "$(command -v pveshare)") == "$cli" && -d $dest && ! -L $dest ]]
tmp=$(mktemp -d /root/pveshare-attachments-live.XXXXXX)
stopped=0
vmid=""
aid=""
trap 'rc=$?; if ((rc)); then printf "\nFAIL: evidence/backups: %s; VM: %s; attachment: %s\n" "$tmp" "${vmid:-none}" "${aid:-none}" >&2; if ((stopped)); then echo "Worker left stopped; inspect evidence before resuming." >&2; fi; fi' EXIT
pass(){ printf 'PASS: %s\n' "$*"; }
cd "$dest"
node=$(python3 -B -c 'import config_manager as c; print(c.check_standalone())')
pveshare --json status > "$tmp/status-before.json"
python3 - "$tmp/status-before.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
assert d["ok"] and not d["errors"]
for s in d["shares"]:
    if s["mount_state"]=="matching": print(s["name"],s["id"])
PY
read -rp 'Existing mounted share ID (read-only use): ' sid
[[ $sid =~ ^[0-9a-f]{32}$ ]]
read -rp 'Optional existing disposable STOPPED CT ID (blank skips CT): ' ctid
[[ -z $ctid || $ctid =~ ^[1-9][0-9]{2,8}$ ]]
echo "Creates and removes one empty VM; optionally adds/removes a bind mount on your disposable stopped CT."
read -rp 'No concurrent admin, guest start or migration. Type TEST: ' confirm
[[ $confirm == TEST ]]
idle(){
    python3 -B operation_queue.py list > "$tmp/queue-$1.json"
    python3 - "$tmp/queue-$1.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
assert d["ok"] and not d["errors"] and not any(r["state"]["status"] in ("queued","running") for r in d["operations"]), "Queue not idle"
PY
}
idle before
mkdir "$tmp/download" "$tmp/backup"
base="https://raw.githubusercontent.com/Samuel-Ovadya/shares_manager/$commit/v2"
while read -r hash file; do
    curl -fsSL "$base/$file" -o "$tmp/download/$file"
    (cd "$tmp/download"; printf '%s  %s\n' "$hash" "$file" | sha256sum -c -)
done <<'HASHES'
20cb56dea493b8e42a41856c3b72774a5378ba185cdf156a91ace432d71d3ba7  pve_share_manager.sh
c540e394f46fe768a885be76a2b76be45ea4f62b3809f7a30adf83186a6cd7d1  config_manager.py
94cedb013f7e1fae144e94b018b38839b08402cc11680914b27fcf93173fda7f  credential_guard.py
b1edae4ab503d97f62dea65b5e0c87248260f7bfa7dd37fb8554f169e7efad94  watcher.py
0a4e1700bc0479e4e9bf62719350e4e40fc2e956861732ce8dc0cc6e3b263849  watcher_service.py
dc8984bb4d7ac0ce3c4515b259c83f6d402a383625c4cc07bf1ea704d1037de4  startup_guard.py
884f0cc17d19b286be818b17232c507872c452a933d64d3eeb05b92c9c222bc8  startup_apply.py
0bb0f10cc9d141fa8fd83608a21aa0ce5788ce89f8a4e48d949ae718054168cc  share_apply.py
5d475d4db7fcc12e067c0dbf18e4f17d8cbbe0bc057ecacbf4625f0861b62f3d  share_teardown.py
96bdeebb75d6af26a7e9191d79595b2b215da91ab33efa23eb2f2cdb34c89935  attachment_manager.py
c7d55bf534dbf7573ba7df964de571c812c09efb67f8e4c5dd7ef000b1fa67e8  attachment_apply.py
31510d4174cca4483fd2da063d7f19c2fb1ffe4cb9f3d10720a01dfc61b38676  operation_queue.py
fcc65dab6f8e60cd93ff5b2f6040787749c1bac06f899ee3d68bcc6b1653e6eb  queue_worker.py
HASHES
bash -n "$tmp/download/pve_share_manager.sh"
python3 -m compileall -q "$tmp/download"
worker_active=0
if systemctl is-active --quiet "$worker"; then worker_active=1; fi
systemctl stop "$worker"
stopped=1
idle stopped
observer_active=0
if systemctl is-active --quiet "$observer"; then observer_active=1; systemctl stop "$observer"; fi
for file in "$tmp/download/"*.py; do
    f=${file##*/}
    if [[ -e $dest/$f ]]; then cp -a "$dest/$f" "$tmp/backup/$f"; fi
    install -m 0644 "$file" "$dest/.$f.new"
    mv -T "$dest/.$f.new" "$dest/$f"
done
cp -a "$cli" "$tmp/backup/pve_share_manager.sh"
install -m 0755 "$tmp/download/pve_share_manager.sh" "$cli.new"
mv -T "$cli.new" "$cli"
if ((observer_active)); then systemctl start "$observer"; fi
python3 -B -c 'import queue_worker, startup_apply; startup_apply.verify_cli()'
pass "Pinned deployment installed; backups retained"
python3 -B attachment_manager.py list > "$tmp/definitions-before.json"
python3 -B config_manager.py list > "$tmp/catalog-before.json"
python3 -B - "$sid" "$ctid" "$node" <<'PY'
import sys,watcher,attachment_manager as am
sid,ctid,node=sys.argv[1:]
d=watcher.observe()
assert d["ok"] and d["warning_count"]==0 and d["inventory_complete_for_absence"]
s=next(s for s in d["shares"] if s["id"]==sid)
assert s["assignment"]=="assigned" and s["registration"]=="present" and s["identity_matches"] and s["observed"]["mount_state"]=="matching"
if ctid:
    assert am.guest_owners().get(ctid)==(node,"lxc")
    assert not any(a["observed"]["vmid"]==ctid for a in d["attachments"])
    assert not any(a["vmid"]==ctid for a in am.list_definitions())
PY
if [[ -n $ctid ]]; then
    [[ $(pct status "$ctid") == "status: stopped" ]]
    pct config "$ctid" > "$tmp/ct-before.conf"
fi
mountpath=$(python3 - "$tmp/catalog-before.json" "$sid" <<'PY'
import json,sys
print(next(s["mount_point"] for s in json.load(open(sys.argv[1]))["shares"] if s["id"]==sys.argv[2]))
PY
)
mountid=$(findmnt -n -o ID --mountpoint "$mountpath")
[[ -n $mountid ]]
vmid=$(pvesh get /cluster/nextid --output-format json | python3 -c 'import json,sys; print(json.load(sys.stdin))')
[[ $vmid =~ ^[1-9][0-9]{2,8}$ ]]
[[ $vmid != "$ctid" ]]
vmname="pveshare-attachment-test-$vmid"
qm create "$vmid" --name "$vmname" --memory 128
[[ $(qm status "$vmid") == "status: stopped" ]]
qm config "$vmid" > "$tmp/vm-before.conf"
action(){
    local action=$1 expected=$2 oid digest
    python3 -B operation_queue.py prepare-attachment-action "$action" --attachment "$aid" > "$tmp/prepared.json"
    read -r oid digest < <(python3 - "$tmp" <<'PY'
import json,sys
from pathlib import Path
p=Path(sys.argv[1]); d=json.loads((p/"prepared.json").read_text())
assert d["ok"]
(p/"request.json").write_text(json.dumps(d["request"]))
print(d["request"]["operation_id"],d["approval_digest"])
PY
)
    python3 -B operation_queue.py enqueue "$tmp/request.json" --approve-digest "$digest" > "$tmp/enqueue-$oid.json"
    python3 -B queue_worker.py once > "$tmp/result-$oid.json"
    python3 -B operation_queue.py get "$oid" > "$tmp/state-$oid.json"
    python3 - "$tmp/state-$oid.json" "$expected" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))["state"]
assert (d["status"],d["result_code"])==("succeeded",sys.argv[2]),d
PY
    pass "$action ($expected)"
}
publish(){
    local typ=$1 guest=$2 rev=$3 desired=$4
    python3 - "$tmp/definition.json" "$aid" "$sid" "$typ" "$guest" "$rev" "$desired" <<'PY'
import json,sys
p,aid,sid,typ,guest,rev,attached=sys.argv[1:]
with open(p,"w") as f:
    json.dump(dict(schema_version=1,revision=int(rev),id=aid,share_id=sid,type=typ,vmid=guest,
                   subdir="",guest_path="/mnt/pveshare-test-"+aid[:12] if typ=="lxc" else "",
                   desired_attached=attached=="true",startup_enabled=False),f)
PY
    python3 -B attachment_manager.py apply "$tmp/definition.json" --expected-revision "$((rev-1))"
}
cycle(){
    local typ=$1 guest=$2
    aid=$(python3 -c 'import uuid; print(uuid.uuid4().hex)')
    echo "=== $typ $guest attachment $aid ==="
    publish "$typ" "$guest" 1 false
    action attachment-register attachment-registered
    action attachment-register attachment-already-registered
    publish "$typ" "$guest" 2 true
    action attachment-attach attachment-attached
    action attachment-attach attachment-already-attached
    publish "$typ" "$guest" 3 false
    action attachment-detach attachment-detached
    action attachment-detach attachment-already-detached
    action attachment-remove attachment-removed
    [[ $(findmnt -n -o ID --mountpoint "$mountpath") == "$mountid" ]]
}
cycle vm "$vmid"
qm config "$vmid" > "$tmp/vm-after.conf"
cmp "$tmp/vm-before.conf" "$tmp/vm-after.conf"
[[ $(qm status "$vmid") == "status: stopped" ]]
grep -Fx "name: $vmname" "$tmp/vm-after.conf"
qm destroy "$vmid"
vmid=""
if [[ -n $ctid ]]; then
    cycle lxc "$ctid"
    pct config "$ctid" > "$tmp/ct-after.conf"
    cmp "$tmp/ct-before.conf" "$tmp/ct-after.conf"
fi
python3 -B attachment_manager.py list > "$tmp/definitions-after.json"
python3 -B config_manager.py list > "$tmp/catalog-after.json"
cmp "$tmp/definitions-before.json" "$tmp/definitions-after.json"
cmp "$tmp/catalog-before.json" "$tmp/catalog-after.json"
pveshare --json status > "$tmp/status-after.json"
python3 - "$tmp" <<'PY'
import json,sys
from pathlib import Path
p=Path(sys.argv[1])
def read(n):
    d=json.loads((p/n).read_text()); assert d["ok"] and not d["errors"]
    for a in d["attachments"]:
        # Stopped CT runtime probe intentionally changed; compare configuration instead.
        if a["type"]=="lxc":
            for k in ("runtime","runtime_reason","observed_guest_paths"): a.pop(k,None)
    return {k:sorted(d[k],key=lambda x:x["id"]) for k in ("shares","attachments")}
assert read("status-before.json")==read("status-after.json"),"Original inventory changed; inspect snapshots"
PY
pass "Original catalogs, guest configurations, share mount ID and production inventory preserved"
if ((worker_active)); then systemctl start "$worker"; fi
stopped=0
echo "TEST COMPLETED. Evidence and backups: $tmp"
