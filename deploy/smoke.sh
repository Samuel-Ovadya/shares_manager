#!/usr/bin/env bash
# Real CT -> node API -> root broker -> queue worker. Metadata-only by default.
set -Eeuo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
[[ $# == 3 || $# == 4 ]] || { echo 'Usage: smoke.sh CTID NODE ORIGIN [--write]'; exit 2; }
ct=$1 node=$2 origin=$3
mode=${4:-read}
[[ $mode == read || $mode == --write ]]
if [[ $mode == --write ]]; then
  echo 'Creates two disposable desired shares and queues a read-only preview. One share exercises native pmxcfs publication directly. Retains these records for inspection; does not register or mount a NAS share.'
  read -rp 'Type TEST: ' answer
  [[ $answer == TEST ]] || exit 1
  /usr/bin/python3 -B /opt/pveshare-api/cluster_transaction.py --check
  (
    cd /opt/pveshare-api
    /usr/bin/python3 -E -s -B - <<'PYCODE'
import secrets
import cluster_catalog as cc
import cluster_transaction as ct
import config_manager as cm
import web_write_broker as w
scope=cc.scope()
sid=secrets.token_hex(16)
rec=w.create_record({"share_id":sid,"name":"pveshare-native-"+sid[:8],"server":"nas.invalid","policy":"manual"},scope.node)
assert ct.transact({"command":"publish-share","node":scope.node,"candidate":rec,"expected_revision":0})["share"]==rec
changed=w.policy_record(rec,scope.node,"on-demand")
assert ct.transact({"command":"publish-share","node":scope.node,"candidate":changed,"expected_revision":1})["share"]==changed
assert cm.read_json(cm.DEFAULT_DIRECTORY/(sid+".json"))==changed
print("PASS: native pmxcfs publication and read-back; disposable share ID:",sid)
PYCODE
  )
fi
/usr/bin/python3 -E -s -B deploy/http-smoke-client.py "$ct" "$node" "$origin" smoke "$mode"
