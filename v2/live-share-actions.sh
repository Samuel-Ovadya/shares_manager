#!/usr/bin/env bash
# Root-only standalone PVE integration test. Never use a production share.
set -Eeuo pipefail
umask 077
[[ $EUID == 0 && -t 0 && $# == 1 && $1 =~ ^[a-f0-9]{40}$ ]] || {
    echo "Usage (interactive root): bash live-share-actions.sh PINNED_COMMIT"; exit 1; }
commit=$1
dest=/opt/pveshare-watcher
cli=/root/pve_share_manager.sh
worker=pveshare-queue-worker.service
observer=pveshare-watcher.service
[[ $(readlink -f "$(command -v pveshare)") == "$cli" && -d $dest && ! -L $dest ]]
tmp=$(mktemp -d /root/pveshare-live.XXXXXX)
sid=""
stopped=0
trap 'rc=$?; if ((rc)); then printf "\nFAIL: stopped at line %s; evidence and backups: %s; test ID: %s\n" "$LINENO" "$tmp" "${sid:-not-created}" >&2; if ((stopped)); then echo "Queue worker intentionally left stopped. Inspect before restarting." >&2; fi; fi' EXIT
pass(){ printf 'PASS: %s\n' "$*"; }
read -rp 'Existing disposable, unregistered SMB share [docker]: ' name
name=${name:-docker}
read -rp 'NAS server (IP or hostname): ' server
[[ -n $server ]]
[[ $name =~ ^[a-zA-Z0-9._-]+$ && $name != . && $name != .. ]]
echo "This upgrades the manager and mounts/unmounts only a disposable test share."
read -rp 'No other administration or queue operations may run during this test. Type TEST to continue: ' confirm
[[ $confirm == TEST ]]
cd "$dest"
# Refuse to interrupt pending work or install on an ambiguous/clustered host.
node=$(python3 -B -c 'import config_manager as c; print(c.check_standalone())')
python3 -B operation_queue.py list > "$tmp/queue-before.json"
python3 - "$tmp/queue-before.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
assert d["ok"] and not d["errors"] and not any(r["state"]["status"] in ("queued","running") for r in d["operations"]), "Queue not idle"
PY
pveshare --json status > "$tmp/status-before.json"
python3 -B config_manager.py list > "$tmp/catalog-before.json"
sid=$(python3 -c 'import uuid; print(uuid.uuid4().hex)')
python3 - "$tmp" "$sid" "$name" "$server" "$node" <<'PY'
import json,sys
from pathlib import Path
import config_manager as c
p,sid,name,server,node=sys.argv[1:]
p=Path(p)
before=json.loads((p/"status-before.json").read_text())
catalog=json.loads((p/"catalog-before.json").read_text())
assert before["ok"] and not before["errors"] and catalog["ok"]
record={"schema_version":1,"revision":1,"id":sid,"name":name,"protocol":"smb",
        "server":server,"credential_ref":sid,"mount_point":f"/mnt/nas/{name}-{sid}",
        "distribution":"selected-nodes","default_mount_policy":"on-demand",
        "nodes":{node:{"mount_policy":"manual"}}}
c.validate_collection(catalog["shares"]+[record])
assert not any(c.endpoint_key(record)==c.endpoint_key({"server":s["dsm_ip"],"name":s["name"]}) for s in before["shares"]), "SMB share is already registered"
assert not Path(record["mount_point"]).exists()
(p/"definition.json").write_text(json.dumps(record))
PY
pass "Standalone, idle queue, disposable share validated"
mkdir "$tmp/download" "$tmp/backup"
base="https://raw.githubusercontent.com/Samuel-Ovadya/shares_manager/$commit/v2"
while read -r hash file; do
    curl -fsSL "$base/$file" -o "$tmp/download/$file"
    (cd "$tmp/download"; printf '%s  %s\n' "$hash" "$file" | sha256sum -c -)
done <<'HASHES'
061fc37bbb4a74c86666f8534d574f21786fa8c46bee75a7c84d0c8d2856fed1  pve_share_manager.sh
c540e394f46fe768a885be76a2b76be45ea4f62b3809f7a30adf83186a6cd7d1  config_manager.py
94cedb013f7e1fae144e94b018b38839b08402cc11680914b27fcf93173fda7f  credential_guard.py
b7aed2b253dab392e609407e79c141cf76d62382617b424e9c9aab72d8dcfb48  watcher.py
0a4e1700bc0479e4e9bf62719350e4e40fc2e956861732ce8dc0cc6e3b263849  watcher_service.py
dc8984bb4d7ac0ce3c4515b259c83f6d402a383625c4cc07bf1ea704d1037de4  startup_guard.py
6072c3145db53b592734d8a9cdc62906d2c6f7e9d0eee38ec681b82fc510bbb3  startup_apply.py
0bb0f10cc9d141fa8fd83608a21aa0ce5788ce89f8a4e48d949ae718054168cc  share_apply.py
462c59273f707bfd8dd57932963febfac67e1634dcd12991be15a4f09e40eea0  share_teardown.py
ca43bde91a828b29f961521690a31c903ececf855fbf5abcd8c639b54712d4e6  operation_queue.py
6105e1bbbf476f2b3f9973e39d3914a39b4aa8c3a5e58c1e3e5715e8e1744ae2  queue_worker.py
HASHES
bash -n "$tmp/download/pve_share_manager.sh"
python3 -m compileall -q "$tmp/download"
pass "Pinned downloads and syntax verified"
systemctl stop "$worker"
stopped=1
python3 -B operation_queue.py list > "$tmp/queue-stopped.json"
python3 - "$tmp/queue-stopped.json" <<'PYQUEUE'
import json,sys
d=json.load(open(sys.argv[1]))
assert d["ok"] and not d["errors"] and not any(r["state"]["status"] in ("queued","running") for r in d["operations"]), "Queue changed before stop"
PYQUEUE
observer_active=0
if systemctl is-active --quiet "$observer"; then
    observer_active=1
    systemctl stop "$observer"
fi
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
python3 -B -c 'import share_apply, operation_queue, queue_worker; import startup_apply; startup_apply.verify_cli()'
pass "Updated worker modules and CLI; backups retained"
# Worker is deliberately stopped so each once consumes only our approved request.
python3 -B config_manager.py apply "$tmp/definition.json" --expected-revision 0
python3 -B credential_guard.py provision "$sid"
action(){
    local action=$1 expected=$2
    python3 -B operation_queue.py prepare-action "$action" --share "$sid" > "$tmp/prepared.json"
    read -r oid digest < <(python3 - "$tmp" <<'PY'
import json,sys
from pathlib import Path
p=Path(sys.argv[1]); d=json.loads((p/"prepared.json").read_text())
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
assert (d["status"],d["result_code"])==("succeeded",sys.argv[2]), d
PY
    pass "$action ($expected)"
}
action share-register share-registered
action share-mount share-mounted
# Update while mounted; capture mount ID before and after. Never change the NAS password.
mountpath="/mnt/nas/$name-$sid"
mountid=$(findmnt -n -o ID --mountpoint "$mountpath")
[[ -n $mountid ]]
token=$(python3 -B credential_guard.py status "$sid" | python3 -c 'import json,sys; print(json.load(sys.stdin)["update_token"])')
echo "Re-enter the currently valid NAS credentials to test replacement without disrupting the mount."
python3 -B credential_guard.py update "$sid" --expected-token "$token"
[[ $(findmnt -n -o ID --mountpoint "$mountpath") == "$mountid" ]]
newtoken=$(python3 -B credential_guard.py status "$sid" | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["readiness"]=="provisioned"; print(d["update_token"])')
[[ $newtoken != "$token" ]]
pass "Credential replaced; mount ID preserved"
action share-unmount share-unmounted
action share-mount share-mounted
action share-unmount share-unmounted
action share-remove share-removed
# Cleanup only the unique test catalog definition, after exact identity and
# local absence checks, under the same infrastructure lock order.
python3 -B - "$tmp" "$node" "$sid" <<'PY'
import json,sys
from pathlib import Path
from contextlib import ExitStack
import config_manager as c, share_teardown as t, startup_apply as a, watcher
p=Path(sys.argv[1]); node,sid=sys.argv[2:]
record=json.loads((p/"definition.json").read_text())
baseline=json.loads((p/"catalog-before.json").read_text())["shares"]
with ExitStack() as stack:
    for lock in a.LOCKS: stack.enter_context(c.local_writer_lock(lock))
    assert c.check_standalone()==node
    t.verify_removed(record); t.mount_safe(record,False)
    observation=watcher.observe()
    t.dependencies_clear(record,node,observation)
    current=c.list_definitions(c.DEFAULT_DIRECTORY)
    assert {r["id"]:r for r in current}=={r["id"]:r for r in baseline+[record]}
    path=c.DEFAULT_DIRECTORY/(sid+".json")
    assert c.read_json(path)==record
    path.unlink()
    assert c.list_definitions(c.DEFAULT_DIRECTORY)==baseline
    # Empty test directory only; no recursive cleanup.
    Path(record["mount_point"]).rmdir()
PY
pass "Disposable definition and directory removed; original catalog restored"
pveshare --json status > "$tmp/status-after.json"
python3 - "$tmp" <<'PY'
import json,sys
from pathlib import Path
p=Path(sys.argv[1])
def read(n):
    d=json.loads((p/n).read_text()); assert d["ok"] and not d["errors"]
    return {k:sorted(d[k],key=lambda x:x["id"]) for k in ("shares","attachments")}
assert read("status-before.json")==read("status-after.json"), "Production inventory changed; inspect snapshots"
PY
pass "Existing production share and attachment observations unchanged"
systemctl start "$worker"
stopped=0
systemctl is-active --quiet "$worker"
echo "TEST COMPLETED. Evidence and software backups: $tmp"
