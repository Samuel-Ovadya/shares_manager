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

import attachment_manager as am
import attachment_apply
import cluster_catalog as cc
import config_manager as cm
import operation_queue as q
import watcher
import share_teardown

EFFECTS = (q.MUTATING_ACTIONS - q.attachment_apply.NEW_ACTIONS) | {"reconcile-apply"}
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
             queue_root=q.DIRECTORY, clock=time.monotonic,
             attachment_directory=am.DIRECTORY, owners=am.guest_owners,
             legacy_fingerprint=am.legacy_fingerprint):
    cm.require(isinstance(message, dict) and isinstance(message.get("command"), str), "invalid-transaction")
    cmd = message["command"]
    fields = {
        "check": set(),
        "publish-share": {"candidate", "expected_revision"},
        "deassign-local-share": {"share_id", "expected_revision", "legacy_fingerprint"},
        "delete-last-share": {"share_id", "expected_revision", "legacy_fingerprint"},
        "publish-attachment": {"candidate", "expected_revision", "legacy_fingerprint"},
        "queue-list": set(),
        "queue-get": {"operation_id"},
        "queue-enqueue-preview": {"request", "approval_digest"},
        "queue-enqueue-effect": {"request", "approval_digest"},
        "queue-prepare-apply": {"preview_id", "snapshot"},
        "queue-claim-effect": {"operation_id", "revision", "worker_id", "boot_id"},
        "queue-expire-effect": {"operation_id", "revision"},
        "queue-check-effect": {"operation_id", "claim", "request"},
        "queue-remove-attachment-effect": {"operation_id", "claim", "request", "legacy_present", "legacy_fingerprint"},
        "queue-finish-effect": {"operation_id", "claim", "status", "code", "result"},
        "queue-review-effect": {"operation_id", "revision"},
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
    if cmd.endswith("-effect") or cmd == "queue-prepare-apply":
        cm.require(expected.mode == "clustered", "cluster-only-effect-command")
    if cmd == "check":
        return {"node":expected.node,"mode":expected.mode}
    if cmd in ("publish-share", "publish-attachment", "deassign-local-share","delete-last-share"):
        # Prevent metadata changes during any active cluster operation. Queue
        # directories are shared; malformed evidence is a blocking condition.
        records=cluster_queue_records(queue_root,directory,guard)
        effect_reservation_clear(records)
        cm.require(not any(r["state"]["status"]=="running" for r in records),"active-or-unverified-operation")
        if cmd == "delete-last-share":
            cm.require(expected.mode=="clustered" and cm.matches(cm.ID,message["share_id"])
                       and type(message["expected_revision"]) is int,"share-deletion-scope-unverified")
            record=next((r for r in cm.list_definitions(directory) if r["id"]==message["share_id"]),None)
            cm.require(record is not None and record["revision"]==message["expected_revision"]
                       and record["distribution"]=="selected-nodes" and set(record["nodes"])=={expected.node},
                       "decommission-other-assigned-nodes-first")
            cm.require(not any((r["request"]["scope"].get("share_id")==record["id"] or r["request"]["scope"].get("kind")=="node")
                               and r["state"]["status"] in ("queued","running","uncertain") for r in records),
                       "share-operations-pending-or-uncertain")
            def recheck():
                guard()
                cm.require(cm.matches(q.SHA,message["legacy_fingerprint"])
                           and legacy_fingerprint()==message["legacy_fingerprint"],"legacy-attachment-changed")
                cm.require(not any(r["share_id"]==record["id"] for r in am.list_definitions(attachment_directory)),
                           "desired-attachment-reference")
                cm.require(not any(os.path.lexists(p) for p in share_teardown.artifacts(record)),
                           "local-registration-or-credential-remains")
                share_teardown.mount_safe(record,False)
                return guard()
            return {"deleted_share_id":cm.delete_definition_locked(directory,record,recheck)}
        if cmd == "deassign-local-share":
            # Root-only native transaction, invoked by the node-local broker
            # while it holds all infrastructure locks around verified absence.
            cm.require(expected.mode=="clustered" and cm.matches(cm.ID,message["share_id"])
                       and type(message["expected_revision"]) is int, "deassignment-scope-unverified")
            record=next((r for r in cm.list_definitions(directory) if r["id"]==message["share_id"]),None)
            cm.require(record is not None and record["revision"]==message["expected_revision"]
                       and record["distribution"]=="selected-nodes" and expected.node in record["nodes"]
                       and len(record["nodes"])>1,"deassignment-revision-or-scope-changed")
            candidate=cm.validate_share({**record,"revision":record["revision"]+1,
                       "nodes":{n:p for n,p in record["nodes"].items() if n!=expected.node}})
            def recheck():
                guard()
                cm.require(cm.matches(q.SHA,message["legacy_fingerprint"]) and
                           legacy_fingerprint()==message["legacy_fingerprint"],"legacy-attachment-changed")
                roster=owners()
                cm.require(not any(r["share_id"]==record["id"] and am.owner(r,roster) in (None,expected.node)
                                   for r in am.list_definitions(attachment_directory)),"local-or-unknown-attachment-reference")
                cm.require(not any(os.path.lexists(p) for p in share_teardown.artifacts(record)),
                           "local-registration-or-credential-remains")
                share_teardown.mount_safe(record,False)
                return guard()
            return {"share":cm.publish_definition(directory,candidate,record["revision"],expected.node,recheck,
                          eligible_nodes=expected.members,deassign_local_node=True)}
        if cmd == "publish-attachment":
            candidate = am.validate(message["candidate"])
            shares = cm.list_definitions(directory)
            share = next((r for r in shares if r["id"] == candidate["share_id"]), None)
            previous = next((r for r in am.list_definitions(attachment_directory) if r["id"] == candidate["id"]), None)
            if previous is None or previous.get("allowed_nodes") != candidate.get("allowed_nodes"):
                am.check_placement(candidate,share,expected.node,expected.members)
            else:
                cm.require(share is not None and cm.effective_policy(share,expected.node,expected.members) is not None,"share-not-assigned")
                cm.require(am.allowed_on(candidate,expected.node) or not candidate["startup_enabled"],"guest-owner-not-allowed")
            def recheck():
                guard()
                cm.require(am.owner(candidate, owners()) == expected.node, "guest-owner-not-local")
                cm.require(cm.matches(q.SHA, message["legacy_fingerprint"]) and
                           legacy_fingerprint() == message["legacy_fingerprint"], "legacy-attachment-changed")
                guard()
            recheck()
            return {"attachment":am.publish(attachment_directory, candidate, message["expected_revision"],
                                             shares, recheck)}
        return {"share":cc.publish_locked(directory,message["candidate"],message["expected_revision"],
                          expected,lambda: (guard() and expected))}
    store=q.Store(queue_root,expected.node,guard,lambda:cm.list_definitions(directory),
                  attachments=lambda:am.list_definitions(attachment_directory))
    def effect_bound(req):
        guard()
        cm.require(req["target_node"] == expected.node and req["operation_type"] in EFFECTS,
                   "effect-not-supported")
        share = next((r for r in store.catalog() if r["id"] == req["scope"]["share_id"]), None)
        cm.require(share is not None and cm.effective_policy(share,expected.node,expected.members) is not None,
                   "share-not-assigned")
        if req["scope"]["kind"] == "attachment":
            item = next((r for r in store.attachments() if r["id"] == req["scope"]["attachment_id"]), None)
            cm.require(item is not None and am.owner(item,owners()) == expected.node,"guest-owner-not-local")
            cm.require(am.allowed_on(item,expected.node) or req["operation_type"] in am.CLEANUP_ACTIONS,"guest-owner-not-allowed")
            if req["operation_type"] == "share-mount":
                cm.require("allowed_nodes" in item and item["desired_attached"]
                           and cm.effective_policy(share,expected.node,expected.members) in ("always","on-demand"),
                           "migration-mount-not-allowed")
        cm.require(req["expected"] == store.expected(req["scope"]),"desired-configuration-changed")
        if req["operation_type"]=="reconcile-apply":
            store.verify_preview(req)
        q.check_time(req,store.clock())
    if cmd == "queue-prepare-apply":
        req = store.prepare_apply(message["preview_id"],message["snapshot"])
        effect_bound(req)
        return {"request":req,"approval_digest":q.digest(req)}
    if cmd == "queue-enqueue-effect":
        req = q.validate_request(message["request"])
        cm.require(q.digest(req)==message["approval_digest"],"explicit-approval-required")
        effect_bound(req)
        return {"operation":store.enqueue(req,message["approval_digest"])}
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
    req = rec["request"]
    if cmd.endswith("-effect"):
        cm.require(req["operation_type"] in EFFECTS,"effect-not-supported")
        if cmd == "queue-expire-effect":
            return {"operation":store.update(message["operation_id"],message["revision"],"expired")}
        if cmd == "queue-review-effect":
            return {"operation":store.review_effect(message["operation_id"],message["revision"])}
        if cmd == "queue-claim-effect":
            records=cluster_queue_records(queue_root,directory,guard)
            if any(r["request"]["operation_type"] in q.MUTATING_ACTIONS|{"reconcile-apply"}
                   and r["state"]["status"] in ("running","uncertain") for r in records):
                return {"busy":True}
            # Stale requests can be claimed, then definitively blocked before
            # any effect; never leave a stale queued request head-of-line.
            return {"operation":store.claim(message["operation_id"],message["revision"],
                                              message["worker_id"],message["boot_id"])}
        if cmd in ("queue-check-effect","queue-remove-attachment-effect"):
            cm.require(req == message["request"] and rec["state"]["status"]=="running"
                       and rec["state"]["claim"] == message["claim"],"claim-conflict")
            effect_bound(req)
            if cmd == "queue-remove-attachment-effect":
                cm.require(req["operation_type"]=="attachment-remove" and type(message["legacy_present"]) is bool
                           and cm.matches(q.SHA,message["legacy_fingerprint"])
                           and legacy_fingerprint()==message["legacy_fingerprint"],"attachment-removal-unverified")
                item=next(r for r in store.attachments() if r["id"]==req["scope"]["attachment_id"])
                cm.require(not item["desired_attached"] and not item["startup_enabled"],"attachment-removal-not-desired")
                def recheck():
                    guard()
                    cm.require(am.owner(item,owners())==expected.node,"guest-owner-changed")
                attachment_apply.erase(item, {} if message["legacy_present"] else None, recheck=recheck,
                                       desired_directory=attachment_directory)
            return {"approved":True}
        return {"operation":store.finish(message["operation_id"],message["claim"],message["status"],
                                           message["code"],message["result"])}
    cm.require(req["operation_type"]=="reconcile-preview","only-preview-supported")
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
    parser.add_argument("--review-effect", metavar="OPERATION_ID")
    args=parser.parse_args()
    try:
        cm.require(os.geteuid()==0, "root-required")
        if args.review_effect and not args.check and not args.locked:
            import sys
            import queue_worker as qw
            cm.require(sys.stdin.isatty() and cm.matches(cm.ID,args.review_effect),"interactive-review-required")
            node=cc.scope().node
            with cm.local_writer_lock(qw.WORKER_LOCK):
                record=transact({"command":"queue-get","node":node,"operation_id":args.review_effect})["operation"]
                cm.require(record["state"]["status"]=="uncertain","not-an-uncertain-effect")
                print("Inspect the actual effect before acknowledging. No retry or repair will be performed.",file=sys.stderr)
                cm.require(input("Type REVIEW "+args.review_effect+": ")=="REVIEW "+args.review_effect,"review-not-confirmed")
                result=transact({"command":"queue-review-effect","node":node,"operation_id":args.review_effect,
                                 "revision":record["state"]["revision"]})
        elif args.check and not args.locked and not args.review_effect:
            result=transact({"command":"check","node":cc.scope().node})
        elif args.locked and not args.check and not args.review_effect:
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
