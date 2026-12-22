"""Native pmxcfs lock transaction boundary for metadata and target queues.

The Perl adapter executes a fixed command inside PVE's domain lock. This
module never executes host effects. Production cluster effect execution stays
disabled until the guarded executor is adapted.
"""
import argparse
from contextlib import ExitStack
import json
import os
import signal
import subprocess
import time

import cluster_catalog as cc
import config_manager as cm
import operation_queue as q
import watcher

MAX = 65536
HELPER = "/opt/pveshare-api/cluster_lock.pl"


def transact(message):
    cm.require(os.geteuid() == 0, "transaction-requires-root")
    payload = json.dumps(message, separators=(",", ":"), ensure_ascii=True)
    cm.require(len(payload) <= MAX, "transaction-too-large")
    p = subprocess.Popen(["/usr/bin/perl", HELPER, payload], stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True,
                         env={"PATH":"/usr/sbin:/usr/bin:/sbin:/bin","LANG":"C.UTF-8"})
    try:
        raw, _ = p.communicate(timeout=35)
        cm.require(p.returncode == 0 and len(raw) <= 4*1024*1024,
                   "native-lock-transaction-failed-or-uncertain")
        result = cm.strict_json(raw, 4*1024*1024)
        cm.require(isinstance(result, dict) and result.get("ok") is True,
                   "native-transaction-rejected-or-uncertain")
        return result
    except subprocess.TimeoutExpired as exc:
        os.killpg(p.pid, signal.SIGKILL)
        p.wait()
        raise cm.ConfigError("native-transaction-timeout-or-uncertain") from exc
    finally:
        if p.poll() is None:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait()


def cluster_queue_records(queue_root, directory, guard):
    """Read every target queue under the one native domain lock.
    Local target directory names are not a source of membership authority.
    Unknown/malformed records block new publication rather than being ignored.
    """
    if not queue_root.exists():
        return []
    cm.require(queue_root.is_dir() and not queue_root.is_symlink(), "unsafe-queue-root")
    records=[]
    for target in sorted(queue_root.iterdir()):
        cm.require(target.is_dir() and not target.is_symlink() and cm.matches(cm.NODE,target.name),
                   "unknown-queue-directory")
        store=q.Store(queue_root,target.name,lambda: (guard() and target.name),lambda:cm.list_definitions(directory))
        listing=store.list()
        cm.require(not listing["errors"],"active-or-unverified-operation")
        records.extend(listing["operations"])
    guard()
    return records


def effect_reservation_clear(records):
    """Future effect claims must serialize across the cluster; uncertainty
    remains a reservation until explicit operator review, never auto-released.
    """
    cm.require(not any(r["request"]["operation_type"] in q.MUTATING_ACTIONS|{"reconcile-apply"}
                       and r["state"]["status"] in ("running","uncertain") for r in records),
               "active-or-uncertain-effect")


def dispatch(message, deadline, *, read_scope=cc.scope, directory=cm.DEFAULT_DIRECTORY,
             queue_root=q.DIRECTORY, clock=time.monotonic):
    cm.require(isinstance(message, dict) and isinstance(message.get("command"), str), "invalid-transaction")
    cmd = message["command"]
    fields = {
        "check": set(),
        "publish-share": {"candidate", "expected_revision"},
        "queue-list": set(),
        "queue-get": {"operation_id"},
        "queue-enqueue-preview": {"request", "approval_digest"},
        "queue-expire-preview": {"operation_id","revision"},
        "queue-claim-preview": {"operation_id", "revision", "worker_id", "boot_id"},
        "queue-finish-preview": {"operation_id", "claim", "status", "code", "result"},
    }
    cm.require(cmd in fields and set(message)=={"command","node"}|fields[cmd], "invalid-transaction-fields")
    expected = read_scope()
    cm.require(expected.node==message["node"], "wrong-target-node")

    def guard():
        cm.require(clock() < deadline and read_scope()==expected, "native-lock-scope-or-deadline-changed")
        return expected.node

    guard()
    if cmd == "check":
        return {"node":expected.node,"mode":expected.mode}
    if cmd == "publish-share":
        # Prevent metadata changes during any active cluster operation. Queue
        # directories are shared; malformed evidence is a blocking condition.
        records=cluster_queue_records(queue_root,directory,guard)
        effect_reservation_clear(records)
        cm.require(not any(r["state"]["status"]=="running" for r in records),"active-or-unverified-operation")
        return {"share":cc.publish_locked(directory,message["candidate"],message["expected_revision"],
                          expected,lambda: (guard() and expected))}
    store=q.Store(queue_root,expected.node,guard,lambda:cm.list_definitions(directory))
    if cmd == "queue-list":
        listing=store.list()
        return {"errors":listing["errors"],"operations":[
            {"operation_id":r["request"]["operation_id"],"operation_type":r["request"]["operation_type"],
             "requested_at":r["request"]["requested_at"],"scope":r["request"]["scope"],
             "state":{k:r["state"].get(k) for k in ("status","revision","claim","result_code","updated_at")},
             "expired_pending":r["expired_pending"]} for r in listing["operations"]]}
    if cmd == "queue-get":
        return {"operation":store.read(message["operation_id"])}
    if cmd == "queue-enqueue-preview":
        req=q.validate_request(message["request"])
        cm.require(req["operation_type"]=="reconcile-preview" and q.digest(req)==message["approval_digest"],
                   "only-approved-preview-supported")
        return {"operation":store.enqueue(req,message["approval_digest"])}
    rec=store.read(message["operation_id"])
    cm.require(rec["request"]["operation_type"]=="reconcile-preview","only-preview-supported")
    if cmd == "queue-expire-preview":
        return {"operation":store.update(message["operation_id"],message["revision"],"expired")}
    if cmd == "queue-claim-preview":
        return {"operation":store.claim(message["operation_id"],message["revision"],message["worker_id"],message["boot_id"])}
    # Only valid result/state transitions are accepted by Store, which rechecks
    # scope immediately before publication. No caller-supplied commands.
    def verify():
        guard()
        if message["status"]=="succeeded":
            cm.require(message["result"]["catalog_fingerprint"] == watcher.fingerprint(store.catalog()),
                       "desired-configuration-changed")
    return {"operation":store.finish(message["operation_id"],message["claim"],message["status"],message["code"],message["result"],before=verify)}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--locked", nargs=2, metavar=("DEADLINE","PAYLOAD"))
    parser.add_argument("--check", action="store_true")
    args=parser.parse_args()
    try:
        cm.require(os.geteuid()==0, "root-required")
        if args.check and not args.locked:
            result=transact({"command":"check","node":cc.scope().node})
        elif args.locked and not args.check:
            deadline=float(args.locked[0])
            cm.require(time.monotonic()<deadline<=time.monotonic()+20,"invalid-lock-deadline")
            message=cm.strict_json(args.locked[1].encode(),MAX)
            # Standalone writers continue to use their existing local locks.
            # Coordinate with those writers while testing native locking on a
            # single node; clustered writers are all gated at this entry point.
            with ExitStack() as locks:
                if cc.scope().mode=="standalone":
                    locks.enter_context(cm.local_writer_lock(cm.LOCK_FILE))
                    locks.enter_context(cm.local_writer_lock(q.LOCK))
                result={"ok":True,**dispatch(message,deadline)}
        else:
            raise cm.ConfigError("invalid-invocation")
        print(json.dumps(result,separators=(",",":")))
        return 0
    except (cm.ConfigError,OSError,ValueError,TypeError,KeyError,OverflowError,RecursionError):
        print('{"ok":false,"error":"native-transaction-rejected-or-uncertain"}')
        return 1


if __name__=="__main__":
    raise SystemExit(main())
