#!/usr/bin/env python3
"""Standalone reconciliation worker; only approved startup policy mutations."""
import argparse
from contextlib import contextmanager, ExitStack
import json
import os
from pathlib import Path
import secrets
import signal
import sys
import time

import config_manager as cm
import operation_queue as q
import watcher
import startup_apply
import share_apply
import attachment_apply
import attachment_manager as am
import credential_guard

WORKER_LOCK = cm.LOCK_DIRECTORY / "operations-worker.lock"
LOCK_WAIT_SECONDS = 3
LOCK_BUSY = "Configuration writer is busy; retry after inspection"
BLOCKERS = {"identity-conflict", "mount-conflict", "unexpected-local-registration",
            "unmanaged-local-share", "nas-unreachable", "service-failed"}


def plan(req, observation, *, mode="standalone"):
    """Produce non-executable candidate descriptions, never CLI argv or repairs."""
    q.need(observation.get("ok") is True and observation.get("read_only") is True
           and observation.get("node") == req["target_node"]
           and observation.get("mode") == mode and mode in ("standalone","clustered"), "invalid-observation")
    if req["scope"]["kind"] == "node":
        q.need(observation["catalog_fingerprint"] == req["expected"]["catalog_fingerprint"],
               "desired-configuration-changed")
    target = req["scope"].get("share_id")
    rows = []
    revisions = {}
    for share in observation["shares"]:
        sid = share["id"]
        if target is not None and sid != target:
            continue
        findings = share["findings"]
        revisions[sid] = share["desired_revision"]
        if target:
            q.need(share["desired_revision"] == req["expected"]["share_revision"],
                   "desired-configuration-changed")
        proposed = []
        if any(f in BLOCKERS for f in findings):
            disposition, proposed = "blocked", ["inspect-conflict"]
        elif any(f.startswith("unknown-") for f in findings):
            disposition, proposed = "unknown", ["inspect-observation"]
        elif findings:
            disposition = "review-required"
            if "missing-registration" in findings:
                # Registration always needs verified provisioned credentials.
                proposed.append("register-after-provisioning")
            if "mount-drift" in findings:
                proposed.append("mount-after-verification")
            if "startup-policy-drift" in findings:
                proposed.append("enable-startup-after-verification" if share["mount_policy"] == "always"
                                else "review-startup-only-disable")
            if not proposed:
                proposed.append("inspect-observation")
        else:
            disposition = "consistent"
        rows.append({"kind":"share", "id":sid, "share_id":sid,
                     "desired_revision":share["desired_revision"], "findings":findings,
                     "candidate_actions":proposed, "disposition":disposition})
    if target:
        q.need(target in revisions, "desired-configuration-changed")
    for attachment in observation["attachments"]:
        observed = attachment["observed"]
        sid = observed["share_id"]
        if target is not None and sid != target:
            continue
        if observed["ownership"] == "remote":
            continue
        findings = attachment["findings"]
        if any(not f.startswith("unknown-") for f in findings):
            disposition, actions = "blocked", ["inspect-attachment"]
        elif findings:
            disposition, actions = "unknown", ["inspect-observation"]
        else:
            disposition, actions = "consistent", []
        rows.append({"kind":"attachment", "id":attachment["id"], "share_id":sid,
                     "desired_revision":revisions.get(sid), "findings":findings,
                     "candidate_actions":actions, "disposition":disposition})
    result = {"read_only": True, "scope": req["scope"],
              "catalog_fingerprint": observation["catalog_fingerprint"],
              "observed_at": observation["observed_at"],
              "warning_count": observation["warning_count"], "items": rows}
    result["plan_digest"] = q.digest(result)
    return q.validate_plan(result, req)


@contextmanager
def queue_lock(wait=LOCK_WAIT_SECONDS, clock=time.monotonic, sleep=time.sleep):
    """Retry only the known transient cooperating lock contention, never a body error."""
    deadline = clock() + wait
    with ExitStack() as stack:
        while True:
            try:
                stack.enter_context(cm.local_writer_lock(q.LOCK))
                break
            except cm.ConfigError as exc:
                left = deadline - clock()
                if str(exc) != LOCK_BUSY or left <= 0:
                    raise
                sleep(min(0.1, left))
        yield


@contextmanager
def production_store():
    node = cm.check_standalone()
    with queue_lock():
        store = q.Store(q.DIRECTORY, node, cm.check_standalone,
                        lambda: cm.list_definitions(cm.DEFAULT_DIRECTORY))
        store.guard()
        yield store
        store.guard()


def consume_once(open_store, worker_id, boot_id, observe=watcher.observe, probe_vms=False,
                 apply_startup=startup_apply.execute, apply_share=share_apply.execute,
                 apply_attachment=attachment_apply.execute):
    """Caller holds dedicated worker lock, not queue lock, across this call."""
    with open_store() as store:
        listing = store.list()
        q.need(not listing["errors"], "queue-incomplete-review-required")
        # Any existing running record belongs to an abandoned worker, because
        # the local worker singleton lock is held. Never automatically replay.
        abandoned = 0
        for rec in listing["operations"]:
            state = rec["state"]
            if state["status"] == "running":
                store.finish(state["operation_id"], state["claim"], "uncertain", "abandoned-claim")
                abandoned += 1
            elif rec["expired_pending"]:
                store.update(state["operation_id"], state["revision"], "expired")
        candidates = [r for r in listing["operations"] if r["state"]["status"] == "queued"
                      and not r["expired_pending"]]
        if not candidates:
            return {"processed": False, "abandoned": abandoned}
        record = min(candidates, key=lambda r: (r["request"]["requested_at"], r["request"]["operation_id"]))
        req, state = record["request"], record["state"]
        oid = req["operation_id"]
        if store.clock() >= q.timestamp(req["expires_at"]):
            store.update(oid, state["revision"], "expired")
            return {"processed": False, "abandoned": abandoned}
        claimed = store.claim(oid, state["revision"], worker_id, boot_id)
        claim = claimed["state"]["claim"]

    if req["operation_type"] == "reconcile-apply" or req["operation_type"] in q.MUTATING_ACTIONS:
        def check_approval():
            with open_store() as store:
                current = store.read(oid)
                q.need(current["request"] == req and current["state"]["status"] == "running"
                       and current["state"]["claim"] == claim, "claim-conflict")
                q.need(not (req["operation_type"]=="share-mount" and req["scope"]["kind"]=="attachment"),"migration-mount-cluster-only")
                q.need(req["expected"] == store.expected(req["scope"]),
                       "desired-configuration-changed")
                if req["operation_type"] == "reconcile-apply":
                    store.verify_preview(req)
                q.check_time(req, store.clock())
        if req["operation_type"] == "reconcile-apply":
            status, code, result = apply_startup(req["approval"]["snapshot"], req["target_node"],
                                                 req["scope"]["share_id"], check_approval)
        elif req["operation_type"] in attachment_apply.ACTIONS:
            status, code, result = apply_attachment(req["operation_type"], req["target_node"],
                                                     req["scope"]["attachment_id"], check_approval)
        else:
            status, code, result = apply_share(req["operation_type"], req["target_node"],
                                               req["scope"]["share_id"], check_approval,
                                               **({"file_mode": req["file_mode"]} if "file_mode" in req else {}))
        # After an effect, report the verified outcome even if the request
        # expires or desired state changes during final persistence.
        with open_store() as store:
            finished = store.finish(oid, claim, status, code, result)
        return {"processed": True, "abandoned": abandoned, "operation": finished}

    # Read fresh catalog/CLI evidence outside the queue lock. Only fixed read-only probes.
    result, status, code = None, "failed", "observation-unavailable"
    try:
        with open_store() as store:
            q.need(store.node == req["target_node"], "wrong-target-node")
            q.check_time(req, store.clock())
            before = store.catalog()
            q.need(req["expected"] == q.expectation(before, req["scope"]),
                   "desired-configuration-changed")
        observed = observe(True, probe_vms)
        result = plan(req, observed)
        # For both scopes require a stable full catalog across the observation,
        # so dependencies/collisions from other shares cannot be stale.
        q.need(result["catalog_fingerprint"] == watcher.fingerprint(before),
               "desired-configuration-changed")
        status, code = "succeeded", "preview-generated"
    except (cm.ConfigError, OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError) as exc:
        result = None
        if isinstance(exc, cm.ConfigError):
            if str(exc) in ("desired-configuration-changed", "catalog-changed-during-poll", "share-not-found"):
                status, code = "blocked", "configuration-changed"
            elif str(exc) == "request-expired":
                status, code = "blocked", "request-expired"
            elif str(exc) == "preview-too-large":
                status, code = "blocked", "preview-too-large"
    with open_store() as store:
        if status == "succeeded":
            try:
                q.check_time(req, store.clock())
                q.need(result["catalog_fingerprint"] == watcher.fingerprint(store.catalog()),
                       "desired-configuration-changed")
            except (cm.ConfigError, OSError) as exc:
                status, code, result = ("blocked", "request-expired" if str(exc) == "request-expired"
                                        else "configuration-changed", None)
        if result is not None and len(json.dumps(result, ensure_ascii=True).encode()) > cm.MAX_DOCUMENT-4096:
            status, code, result = "blocked", "preview-too-large", None
        def recheck():
            if status == "succeeded":
                q.need(result["catalog_fingerprint"] == watcher.fingerprint(store.catalog()),
                       "desired-configuration-changed")
        finished = store.finish(oid, claim, status, code, result, before=recheck)
        return {"processed": True, "abandoned": abandoned, "operation": finished}


def registration_attempted(history, action, resource):
    """Don't replay failed, uncertain or manually removed registrations.
    A completed explicit share removal clears the earlier registration intent;
    a fresh, independently provisioned credential is still required.
    """
    key = "share_id" if action == "share-register" else "attachment_id"
    last = None
    for row in history:
        req = row.get("request", row)
        scope = req["scope"]
        if scope.get(key) != resource or req["operation_type"] not in (action, "share-remove"):
            continue
        rank = (req["requested_at"], req["operation_id"])
        if last is None or rank > last[0]:
            last = (rank, req["operation_type"], row["state"]["status"])
    return last is not None and not (last[1] == "share-remove" and last[2] == "succeeded")


def registration_request(observation, node, mode, records, attachments, history):
    """Reuse existing CAS request preparation and explicit local-root queue."""
    if observation.get("catalog_fingerprint") != watcher.fingerprint(records):
        return None
    if observation.get("attachment_catalog", {}).get("fingerprint") != am.fingerprint(attachments):
        return None
    shares = {r["id"]:r for r in records}
    items = {r["id"]:r for r in attachments}
    for action, resource, rev in watcher.registration_candidates(observation, node, mode):
        if registration_attempted(history, action, resource):
            continue
        record = (shares if action == "share-register" else items).get(resource)
        if record is None or record["revision"] != rev:
            continue
        return (q.prepare_action(records,node,action,resource) if action == "share-register"
                else q.prepare_attachment(records,attachments,node,action,resource))
    return None


def possible_registration(node, records, attachments, history, *, readiness=credential_guard.readiness,
                          owners=am.guest_owners, exists=os.path.lexists):
    # Cheap catalog/local file metadata preflight; don't run CLI observation
    # scans when there is no new registration intent on this node.
    assigned={r["id"]:r for r in records if cm.effective_policy(r,node,{node}) is not None}
    if any(not registration_attempted(history,"share-register",sid)
           and not exists(watcher.LOCAL_RECORDS/(sid+".conf"))
           and readiness(record,node)=="provisioned" for sid,record in assigned.items()):
        return True
    pending=[item for item in attachments if item["share_id"] in assigned
             and not registration_attempted(history,"attachment-register",item["id"])
             and not exists(attachment_apply.LEGACY/(item["id"]+".conf"))]
    if not pending:
        return False
    roster=owners()
    return any(am.owner(item,roster)==node and am.allowed_on(item,node) for item in pending)


def auto_register_standalone(open_store=production_store, observe=watcher.observe):
    with open_store() as store:
        listing=store.list()
        q.need(not listing["errors"],"queue-incomplete-review-required")
        node,records,attachments=store.node,store.catalog(),store.attachments()
    if not possible_registration(node,records,attachments,listing["operations"]):
        return False
    # Heavy live evidence outside the queue lock. No NAS or VM-agent probes.
    observed = observe()
    with open_store() as store:
        listing = store.list()
        q.need(not listing["errors"], "queue-incomplete-review-required")
        req = registration_request(observed,store.node,"standalone",
                                   store.catalog(),store.attachments(),listing["operations"])
        if req is not None:
            store.enqueue(req,q.digest(req))
            return True
    return False


def boot_id():
    value = Path("/proc/sys/kernel/random/boot_id").read_text().strip().replace("-", "")
    q.need(cm.matches(cm.ID, value), "invalid-boot-id")
    return value


def stop(_signal, _frame):
    raise SystemExit(0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("once", "run"))
    parser.add_argument("--probe-vms", action="store_true", help="Opt in to trusted local VM agent probes")
    args = parser.parse_args()
    try:
        q.need(os.geteuid() == 0, "worker-requires-root")
        cm.check_standalone()
        worker_id, boot = secrets.token_hex(16), boot_id()
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        with cm.local_writer_lock(WORKER_LOCK):
            next_discovery = 0
            while True:
                result = consume_once(production_store, worker_id, boot, probe_vms=args.probe_vms)
                if args.command == "once":
                    print(json.dumps({"ok": True, "read_only": result.get("operation", {}).get("request", {}).get("operation_type") in (None, "reconcile-preview"), **result}, separators=(",", ":")))
                    return 0
                if result["processed"] or result["abandoned"]:
                    # Avoid raw observations in journal.
                    print("pveshare-queue: operation state updated", file=sys.stderr, flush=True)
                if not result["processed"] and time.monotonic() >= next_discovery:
                    next_discovery = time.monotonic() + 20
                    try:
                        auto_register_standalone()
                    except (cm.ConfigError, OSError, ValueError, KeyError, TypeError):
                        # Defer on contention or unverifiable evidence; no replay.
                        pass
                time.sleep(2)
    except (cm.ConfigError, OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
        # A crash/failure after claim leaves running until a later worker
        # marks it uncertain. No automatic retry or rerouting.
        print(json.dumps({"ok": False, "error": "worker-unavailable"}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
