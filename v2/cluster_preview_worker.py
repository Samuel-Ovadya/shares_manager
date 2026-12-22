"""Explicit opt-in cluster preview worker. Never executes mount or guest effects."""
import argparse
import json
import os
import secrets
import time

import cluster_catalog as cc
import cluster_transaction as ct
import config_manager as cm
import operation_queue as q
import queue_worker as qw
import watcher


def consume(node, worker, boot, transaction=ct.transact, observe=watcher.observe,
            catalog=lambda:cm.list_definitions(cm.DEFAULT_DIRECTORY), read_scope=cc.scope):
    expected=read_scope()
    cm.require(expected.mode=="clustered" and expected.node==node,"cluster-worker-unverified")

    def call(command, **fields):
        cm.require(read_scope()==expected,"cluster-scope-changed")
        return transaction({"command":command,"node":node,**fields})

    rows=call("queue-list")
    cm.require(not rows["errors"],"queue-incomplete-review-required")
    abandoned=0
    for row in rows["operations"]:
        state=row["state"]
        cm.require(row["operation_type"]=="reconcile-preview","cluster-effect-queue-unsupported")
        if state["status"]=="running":
            call("queue-finish-preview",operation_id=row["operation_id"],claim=state["claim"],
                 status="uncertain",code="abandoned-claim",result=None)
            abandoned+=1
        elif row["expired_pending"]:
            call("queue-expire-preview",operation_id=row["operation_id"],revision=state["revision"])
    queued=[r for r in rows["operations"] if r["state"]["status"]=="queued" and not r["expired_pending"]]
    if not queued:
        return {"processed":False,"abandoned":abandoned}
    chosen=min(queued,key=lambda r:(r["requested_at"],r["operation_id"]))
    oid=chosen["operation_id"]
    record=call("queue-claim-preview",operation_id=oid,revision=chosen["state"]["revision"],
                worker_id=worker,boot_id=boot)["operation"]
    req,claim=record["request"],record["state"]["claim"]
    result=None
    try:
        q.check_time(req,q.utcnow())
        before=catalog()
        cm.require(req["expected"]==q.expectation(before,req["scope"]),"desired-configuration-changed")
        observation=observe(True,False)
        result=qw.plan(req,observation,mode="clustered")
        cm.require(result["catalog_fingerprint"]==watcher.fingerprint(before),"desired-configuration-changed")
        cm.require(len(json.dumps(result,ensure_ascii=True).encode())<=cm.MAX_DOCUMENT-4096,"preview-too-large")
        status,code="succeeded","preview-generated"
    except (cm.ConfigError,OSError,ValueError,KeyError,TypeError,OverflowError,RecursionError) as exc:
        result=None
        reason=str(exc)
        status,code=("blocked","configuration-changed") if reason in (
            "desired-configuration-changed","catalog-changed-during-poll","share-not-found") else (
            ("blocked",reason) if reason in ("request-expired","preview-too-large") else ("failed","observation-unavailable"))
    # A rejected/uncertain finish must not be replayed; the next worker can
    # mark a surviving running record uncertain under the same native lock.
    finished=call("queue-finish-preview",operation_id=oid,claim=claim,status=status,code=code,result=result)
    return {"processed":True,"abandoned":abandoned,"operation":finished["operation"]}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command",choices=("once","run"))
    args=parser.parse_args()
    try:
        cm.require(os.geteuid()==0,"root-required")
        scope=cc.scope()
        cm.require(scope.mode=="clustered","cluster-only")
        worker,boot=secrets.token_hex(16),qw.boot_id()
        with cm.local_writer_lock(qw.WORKER_LOCK):
            while True:
                result=consume(scope.node,worker,boot)
                if args.command=="once":
                    print(json.dumps({"ok":True,**result},separators=(",",":")))
                    return 0
                if result["processed"] or result["abandoned"]:
                    print("cluster preview state updated",flush=True)
                time.sleep(2)
    except (cm.ConfigError,OSError,ValueError,KeyError,TypeError,OverflowError,RecursionError):
        print('{"ok":false,"error":"cluster-preview-worker-unavailable"}')
        return 1


if __name__=="__main__":
    raise SystemExit(main())
