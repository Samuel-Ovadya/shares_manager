"""Cluster queue worker; effects require an explicit opt-in and native claim."""
import argparse
from functools import partial
import json
import os
import secrets
import time

import cluster_catalog as cc
import cluster_transaction as ct
import config_manager as cm
import attachment_apply
import attachment_manager as am
import attachment_startup
import share_apply
import startup_apply
import startup_guard
import operation_queue as q
import queue_worker as qw
import watcher


def consume(node, worker, boot, transaction=ct.transact, observe=watcher.observe,
            catalog=lambda:cm.list_definitions(cm.DEFAULT_DIRECTORY), read_scope=cc.scope,
            effects=False, apply_share=share_apply.execute, apply_attachment=attachment_apply.execute,
            apply_startup=startup_apply.execute):
    expected=read_scope()
    cm.require(expected.mode=="clustered" and expected.node==node,"cluster-worker-unverified")

    def check_node():
        cm.require(read_scope()==expected,"cluster-scope-changed")
        return expected.node

    def call(command, **fields):
        check_node()
        return transaction({"command":command,"node":node,**fields})

    rows=call("queue-list")
    cm.require(not rows["errors"],"queue-incomplete-review-required")
    abandoned=0
    for row in rows["operations"]:
        state=row["state"]
        is_effect=row["operation_type"] in ct.EFFECTS
        cm.require(row["operation_type"]=="reconcile-preview" or is_effect,"cluster-effect-queue-unsupported")
        suffix="effect" if is_effect else "preview"
        if state["status"]=="running":
            call("queue-finish-"+suffix,operation_id=row["operation_id"],claim=state["claim"],
                 status="uncertain",code="abandoned-claim",result=None)
            abandoned+=1
        elif row["expired_pending"]:
            call("queue-expire-"+suffix,operation_id=row["operation_id"],revision=state["revision"])
    queued=[r for r in rows["operations"] if r["state"]["status"]=="queued" and not r["expired_pending"]
            and (effects or r["operation_type"]=="reconcile-preview")]
    if not queued:
        return {"processed":False,"abandoned":abandoned}
    chosen=min(queued,key=lambda r:(r["requested_at"],r["operation_id"]))
    oid=chosen["operation_id"]
    is_effect=chosen["operation_type"] in ct.EFFECTS
    claimed=call("queue-claim-"+("effect" if is_effect else "preview"),operation_id=oid,
                 revision=chosen["state"]["revision"],worker_id=worker,boot_id=boot)
    if claimed.get("busy"):
        return {"processed":False,"abandoned":abandoned,"effect_reserved":True}
    record=claimed["operation"]
    req,claim=record["request"],record["state"]["claim"]
    if is_effect:
        action=req["operation_type"]
        def approval():
            cm.require(call("queue-check-effect",operation_id=oid,claim=claim,request=req)["approved"] is True,
                       "effect-approval-lost")
        if action=="reconcile-apply":
            status,code,result=apply_startup(req["approval"]["snapshot"],node,req["scope"]["share_id"],approval,
                inspect=partial(startup_guard.inspect,mode="clustered",check_node=check_node))
        elif action in attachment_apply.ACTIONS:
            def delete(item,row):
                cm.require(item["id"]==req["scope"]["attachment_id"],"attachment-identity-changed")
                reply=call("queue-remove-attachment-effect",operation_id=oid,claim=claim,request=req,
                           legacy_present=row is not None,legacy_fingerprint=attachment_apply.am.legacy_fingerprint())
                cm.require(reply["approved"] is True,"native-removal-unverified")
            status,code,result=apply_attachment(action,node,req["scope"]["attachment_id"],approval,
                mode="clustered",check_node=check_node,delete=delete,
                check_dependency=partial(attachment_startup.dependency,mode="clustered"))
        else:
            status,code,result=apply_share(action,node,req["scope"]["share_id"],approval,
                mode="clustered",check_node=check_node)
        # A failed scope recheck leaves the reservation intact. Any later
        # worker marks it uncertain; no replay or migration to a new owner.
        finished=call("queue-finish-effect",operation_id=oid,claim=claim,status=status,code=code,result=result)
        return {"processed":True,"abandoned":abandoned,"operation":finished["operation"]}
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


def auto_register_cluster(node, transaction=ct.transact, observe=watcher.observe,
                          catalog=lambda:cm.list_definitions(cm.DEFAULT_DIRECTORY),
                          attachments=am.list_definitions, read_scope=cc.scope):
    scope = read_scope()
    cm.require(scope.mode == "clustered" and scope.node == node,"cluster-worker-unverified")
    history = transaction({"command":"queue-list","node":node})
    cm.require(not history["errors"] and read_scope() == scope,"cluster-scope-or-queue-unverified")
    if not qw.possible_registration(node,catalog(),attachments(),history["operations"]):
        return False
    observed = observe()
    history = transaction({"command":"queue-list","node":node})
    cm.require(not history["errors"] and read_scope() == scope,"cluster-scope-or-queue-unverified")
    req = qw.registration_request(observed,node,"clustered",catalog(),attachments(),history["operations"])
    if req is not None:
        cm.require(read_scope() == scope,"cluster-scope-changed")
        transaction({"command":"queue-enqueue-effect","node":node,"request":req,"approval_digest":q.digest(req)})
        return True
    return False


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command",choices=("once","run"))
    parser.add_argument("--effects",action="store_true",help="Explicitly enable cluster runtime actions")
    args=parser.parse_args()
    try:
        cm.require(os.geteuid()==0,"root-required")
        scope=cc.scope()
        cm.require(scope.mode=="clustered","cluster-only")
        worker,boot=secrets.token_hex(16),qw.boot_id()
        with cm.local_writer_lock(qw.WORKER_LOCK):
            next_discovery=0
            while True:
                result=consume(scope.node,worker,boot,effects=args.effects)
                if args.command=="once":
                    print(json.dumps({"ok":True,**result},separators=(",",":")))
                    return 0
                if result["processed"] or result["abandoned"]:
                    print("cluster queue state updated",flush=True)
                if args.effects and not result["processed"] and time.monotonic() >= next_discovery:
                    next_discovery=time.monotonic()+20
                    try:
                        auto_register_cluster(scope.node)
                    except (cm.ConfigError,OSError,ValueError,KeyError,TypeError):
                        pass
                time.sleep(2)
    except (cm.ConfigError,OSError,ValueError,KeyError,TypeError,OverflowError,RecursionError):
        print('{"ok":false,"error":"cluster-preview-worker-unavailable"}')
        return 1


if __name__=="__main__":
    raise SystemExit(main())
