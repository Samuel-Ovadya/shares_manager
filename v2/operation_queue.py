#!/usr/bin/env python3
"""Standalone queue metadata and preview claims. Never executes infrastructure operations."""
import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import tempfile

import config_manager as cm
import watcher

DIRECTORY = cm.PVE_ROOT / "share-manager" / "operations"
LOCK = cm.LOCK_DIRECTORY / "operations.lock"
MAX_PENDING = 256
MAX_RECORDS = 512
MAX_TTL = 300
SHA = re.compile(r"[a-f0-9]{64}")
FILE = re.compile(r"([a-f0-9]{32})\.(request|state)\.json")
REQUEST_FIELDS = {"schema_version", "operation_id", "operation_type", "target_node",
                  "scope", "expected", "requested_at", "expires_at", "actor"}
STATE_FIELDS = {"schema_version", "operation_id", "request_digest", "target_node",
                "revision", "status", "updated_at", "result_code"}
WORKER_FIELDS = STATE_FIELDS | {"claim", "result"}
WORKER_CODES = {"succeeded": {"preview-generated"},
                "blocked": {"configuration-changed", "request-expired", "preview-too-large"},
                "failed": {"observation-unavailable"},
                "uncertain": {"abandoned-claim"}}
FINDINGS = {"unmanaged-local-share", "unexpected-local-registration", "unknown-assignment",
            "identity-conflict", "missing-registration", "unknown-registration", "mount-conflict",
            "unknown-mount", "mount-drift", "unknown-startup-policy", "startup-policy-drift",
            "nas-unreachable", "service-failed", "unknown-owner", "attachment-conflict",
            "attachment-bookkeeping-mismatch", "unknown-attachment-config", "guest-mount-conflict",
            "guest-mount-absent", "unknown-guest-runtime", "dependency-inconsistency",
            "dependency-not-verified"}
ACTIONS = {"register-after-provisioning", "mount-after-verification",
           "enable-startup-after-verification", "review-startup-only-disable",
           "inspect-conflict", "inspect-attachment", "inspect-observation"}
MAX_PLAN_ITEMS = 128
# Legacy queued/cancelled/expired state shape remains unchanged.
TERMINAL = {"cancelled": "cancelled-by-operator", "expired": "request-expired"}


def need(condition, code):
    cm.require(condition, code)


def utcnow():
    return dt.datetime.now(dt.timezone.utc)


def iso(value):
    return value.isoformat()


def timestamp(value):
    need(isinstance(value, str) and len(value) <= 40, "invalid-timestamp")
    try:
        parsed = dt.datetime.fromisoformat(value)
    except (ValueError, OverflowError) as exc:
        raise cm.ConfigError("invalid-timestamp") from exc
    need(parsed.tzinfo is not None and parsed.utcoffset() == dt.timedelta(0)
         and iso(parsed) == value, "timestamp-must-be-canonical-utc")
    return parsed


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=True).encode()).hexdigest()


def validate_request(req):
    need(isinstance(req, dict) and set(req) == REQUEST_FIELDS, "invalid-request-fields")
    need(type(req["schema_version"]) is int and req["schema_version"] == 1, "invalid-schema")
    need(cm.matches(cm.ID, req["operation_id"]) and cm.matches(cm.NODE, req["target_node"]),
         "invalid-operation-identity")
    need(req["operation_type"] == "reconcile-preview", "unsupported-operation")
    need(req["actor"] == "local-root", "invalid-actor")
    scope, expected = req["scope"], req["expected"]
    need(isinstance(scope, dict) and isinstance(expected, dict), "invalid-scope")
    if scope.get("kind") == "node":
        need(set(scope) == {"kind"} and set(expected) == {"catalog_fingerprint"}
             and cm.matches(SHA, expected["catalog_fingerprint"]), "invalid-node-scope")
    elif scope.get("kind") == "share":
        need(set(scope) == {"kind", "share_id"} and cm.matches(cm.ID, scope["share_id"])
             and set(expected) == {"share_revision", "share_digest"}
             and type(expected["share_revision"]) is int
             and 1 <= expected["share_revision"] <= 2**53 - 1
             and cm.matches(SHA, expected["share_digest"]), "invalid-share-scope")
    else:
        raise cm.ConfigError("invalid-scope")
    duration = (timestamp(req["expires_at"]) - timestamp(req["requested_at"])).total_seconds()
    need(1 <= duration <= MAX_TTL, "invalid-request-lifetime")
    return req


def validate_plan(plan, req):
    fields = {"read_only", "scope", "catalog_fingerprint", "observed_at",
              "warning_count", "items", "plan_digest"}
    need(isinstance(plan, dict) and set(plan) == fields and plan["read_only"] is True
         and plan["scope"] == req["scope"] and cm.matches(SHA, plan["catalog_fingerprint"]),
         "invalid-preview-plan")
    if req["scope"]["kind"] == "node":
        need(plan["catalog_fingerprint"] == req["expected"]["catalog_fingerprint"],
             "preview-catalog-mismatch")
    timestamp(plan["observed_at"])
    need(type(plan["warning_count"]) is int and 0 <= plan["warning_count"] <= watcher.MAX_ROWS,
         "invalid-preview-warnings")
    rows = plan["items"]
    need(isinstance(rows, list) and len(rows) <= MAX_PLAN_ITEMS, "preview-too-large")
    seen = set()
    for row in rows:
        need(isinstance(row, dict) and set(row) == {"kind", "id", "share_id", "desired_revision",
             "findings", "candidate_actions", "disposition"}, "invalid-preview-item")
        need(row["kind"] in ("share", "attachment") and watcher.safe_id(row["id"])
             and watcher.safe_id(row["share_id"]), "invalid-preview-identity")
        key = (row["kind"], row["id"])
        need(key not in seen, "duplicate-preview-item")
        seen.add(key)
        if row["kind"] == "share":
            need(row["id"] == row["share_id"], "invalid-preview-identity")
        if req["scope"]["kind"] == "share":
            need(row["share_id"] == req["scope"]["share_id"], "preview-outside-scope")
        rev = row["desired_revision"]
        if req["scope"]["kind"] == "share":
            need(rev == req["expected"]["share_revision"], "preview-revision-mismatch")
        need(rev is None or (type(rev) is int and 1 <= rev <= 2**53-1), "invalid-preview-revision")
        for field, allowed in (("findings", FINDINGS), ("candidate_actions", ACTIONS)):
            values = row[field]
            need(isinstance(values, list) and len(values) <= len(allowed)
                 and all(isinstance(v, str) and v in allowed for v in values)
                 and len(set(values)) == len(values), "invalid-preview-codes")
        need(row["disposition"] in ("consistent", "review-required", "blocked", "unknown"),
             "invalid-preview-disposition")
    need(plan["plan_digest"] == digest({k:v for k,v in plan.items() if k != "plan_digest"}),
         "preview-digest-mismatch")
    return plan


def validate_state(state, req):
    validate_request(req)
    need(isinstance(state, dict) and set(state) in (STATE_FIELDS, WORKER_FIELDS), "invalid-state-fields")
    need(type(state["schema_version"]) is int and state["schema_version"] == 1
         and state["operation_id"] == req["operation_id"]
         and state["target_node"] == req["target_node"]
         and state["request_digest"] == digest(req), "state-request-mismatch")
    updated = timestamp(state["updated_at"])
    need(updated >= timestamp(req["requested_at"]), "invalid-state-timestamp")
    status = state["status"]
    need(type(state["revision"]) is int and isinstance(status, str), "invalid-state")
    if set(state) == STATE_FIELDS:
        if status == "queued":
            need(state["revision"] == 1 and state["result_code"] is None
                 and updated < timestamp(req["expires_at"]), "invalid-queued-state")
        else:
            need(status in TERMINAL and state["revision"] == 2
                 and state["result_code"] == TERMINAL[status], "unsupported-state")
            if status == "expired":
                need(updated >= timestamp(req["expires_at"]), "premature-expiry")
    else:
        claim = state["claim"]
        need(isinstance(claim, dict) and set(claim) == {"worker_id", "boot_id", "claimed_at"}
             and cm.matches(cm.ID, claim["worker_id"]) and cm.matches(cm.ID, claim["boot_id"]),
             "invalid-worker-claim")
        claimed = timestamp(claim["claimed_at"])
        need(timestamp(req["requested_at"]) <= claimed <= updated
             and claimed < timestamp(req["expires_at"]), "invalid-claim-time")
        if status == "running":
            need(state["revision"] == 2 and state["result_code"] is None
                 and state["result"] is None and claimed == updated, "invalid-running-state")
        else:
            need(status in WORKER_CODES and state["revision"] == 3
                 and isinstance(state["result_code"], str)
                 and state["result_code"] in WORKER_CODES[status], "invalid-worker-result")
            if status == "succeeded":
                need(updated < timestamp(req["expires_at"]), "preview-expired")
                validate_plan(state["result"], req)
                observed = timestamp(state["result"]["observed_at"])
                need(claimed <= observed <= updated, "invalid-preview-time")
            else:
                need(state["result"] is None, "unexpected-worker-result")
    return state


def check_time(req, now):
    need(timestamp(req["requested_at"]) <= now, "request-not-yet-valid")
    need(now < timestamp(req["expires_at"]), "request-expired")


def expectation(records, scope):
    cm.validate_collection(records)
    if scope["kind"] == "node":
        return {"catalog_fingerprint": watcher.fingerprint(records)}
    record = next((r for r in records if r["id"] == scope["share_id"]), None)
    need(record is not None, "share-not-found")
    return {"share_revision": record["revision"], "share_digest": digest(record)}


def prepare(records, node, share_id=None, ttl=MAX_TTL, operation_id=None, now=None):
    now = utcnow() if now is None else now
    need(type(ttl) is int and 1 <= ttl <= MAX_TTL, "invalid-request-lifetime")
    need(share_id is None or cm.matches(cm.ID, share_id), "invalid-share-scope")
    scope = {"kind": "node"} if share_id is None else {"kind": "share", "share_id": share_id}
    req = {"schema_version": 1, "operation_id": operation_id or secrets.token_hex(16),
           "operation_type": "reconcile-preview", "target_node": node, "scope": scope,
           "expected": expectation(records, scope), "requested_at": iso(now),
           "expires_at": iso(now+dt.timedelta(seconds=ttl)), "actor": "local-root"}
    return validate_request(req)


def initial_state(req, now):
    check_time(req, now)
    return validate_state({"schema_version": 1, "operation_id": req["operation_id"],
                           "request_digest": digest(req), "target_node": req["target_node"],
                           "revision": 1, "status": "queued", "updated_at": iso(now),
                           "result_code": None}, req)


def transition(req, state, expected_revision, status, now):
    validate_state(state, req)
    need(type(expected_revision) is int and expected_revision == state["revision"],
         "state-revision-conflict")
    need(state["status"] == "queued" and isinstance(status, str) and status in TERMINAL,
         "invalid-transition")
    need(now >= timestamp(state["updated_at"]), "clock-uncertain")
    if status == "expired":
        need(now >= timestamp(req["expires_at"]), "request-not-expired")
    else:
        check_time(req, now)
    return validate_state({**state, "revision": state["revision"]+1, "status": status,
                           "updated_at": iso(now), "result_code": TERMINAL[status]}, req)


def safe_dir(path, create=False):
    if not os.path.lexists(path):
        if not create:
            return False
        path.mkdir()
    st = path.lstat()
    need(stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid()
         and not st.st_mode & 0o022, "unsafe-queue-directory")
    return True


class Store:
    """Internal storage API; production calls always hold the standalone queue lock."""
    def __init__(self, root, node, recheck, catalog, clock=utcnow):
        need(cm.matches(cm.NODE, node), "invalid-node")
        self.root, self.node = root, node
        self.directory = root / node
        self.recheck, self.catalog, self.clock = recheck, catalog, clock

    def guard(self):
        need(self.recheck() == self.node, "deployment-changed")

    def available(self, create=False):
        # Parent is the application directory inside verified pmxcfs.
        for path in (self.root.parent, self.root, self.directory):
            if not safe_dir(path, create):
                return False
        return True

    def path(self, oid, kind):
        need(cm.matches(cm.ID, oid) and kind in ("request", "state"), "invalid-operation-id")
        return self.directory / (oid+"."+kind+".json")

    def ids(self):
        if not self.available():
            return []
        ids = set()
        count = 0
        for p in self.directory.iterdir():
            count += 1
            need(count <= MAX_RECORDS*3, "queue-directory-limit")
            # Our unpublished temporary files are ignored, not treated as committed.
            if p.name.startswith(".operation-"):
                continue
            m = FILE.fullmatch(p.name)
            need(m is not None, "unexpected-queue-entry")
            ids.add(m[1])
            need(len(ids) <= MAX_RECORDS, "queue-record-limit")
        return sorted(ids)

    def read(self, oid):
        need(self.available(), "operation-not-found")
        rp, sp = self.path(oid, "request"), self.path(oid, "state")
        present = (os.path.lexists(rp), os.path.lexists(sp))
        need(any(present), "operation-not-found")
        need(all(present), "incomplete-operation-review-required")
        req = validate_request(cm.read_json(rp))
        need(req["operation_id"] == oid and req["target_node"] == self.node,
             "request-path-mismatch")
        state = validate_state(cm.read_json(sp), req)
        return {"request": req, "state": state,
                "expired_pending": state["status"] == "queued"
                and self.clock() >= timestamp(req["expires_at"])}

    def list(self):
        self.guard()
        records, errors = [], []
        for oid in self.ids():
            try:
                records.append(self.read(oid))
            except cm.ConfigError:
                errors.append({"operation_id": oid, "error": "invalid-or-incomplete-operation"})
        self.guard()
        return {"operations": records, "errors": errors}

    def publish(self, target, value, prior=None, before=None):
        payload = (json.dumps(value, sort_keys=True, separators=(",", ":"))+"\n").encode()
        need(len(payload) <= cm.MAX_DOCUMENT, "queue-document-limit")
        temp = None
        try:
            fd, path = tempfile.mkstemp(prefix=".operation-", dir=self.directory)
            temp = Path(path)
            with os.fdopen(fd, "wb") as f:
                f.write(payload)
            self.guard()
            need(self.available(), "queue-directory-unavailable")
            if prior is None:
                need(not os.path.lexists(target), "operation-already-exists")
            else:
                need(cm.read_json(target) == prior, "state-changed")
            if before is not None:
                before()
            self.guard()
            os.replace(temp, target)
            temp = None
            need(cm.read_json(target) == value, "publication-outcome-uncertain")
        except OSError as exc:
            raise cm.ConfigError("publication-failed-or-uncertain") from exc
        finally:
            if temp is not None:
                try:
                    temp.unlink()
                except OSError:
                    pass

    def enqueue(self, req):
        validate_request(req)
        self.guard()
        need(req["target_node"] == self.node, "wrong-target-node")
        oid = req["operation_id"]
        if self.available() and (os.path.lexists(self.path(oid, "request"))
                                 or os.path.lexists(self.path(oid, "state"))):
            record = self.read(oid)
            need(record["request"] == req, "operation-id-conflict")
            return {**record, "deduplicated": True}
        check_time(req, self.clock())
        need(req["expected"] == expectation(self.catalog(), req["scope"]),
             "desired-configuration-changed")
        listing = self.list()
        need(not listing["errors"], "queue-incomplete-review-required")
        records = listing["operations"]
        need(len(records) < MAX_RECORDS, "queue-record-limit")
        need(sum(r["state"]["status"] == "queued" for r in records) < MAX_PENDING,
             "queue-pending-limit")
        self.guard()
        self.available(create=True)
        def check_bound():
            check_time(req, self.clock())
            need(req["expected"] == expectation(self.catalog(), req["scope"]),
                 "desired-configuration-changed")
        # Two records are not a transaction. A missing counterpart is never
        # recreated automatically, even on retry: operator review is required.
        self.publish(self.path(oid, "request"), req, before=check_bound)
        state = initial_state(req, self.clock())
        self.publish(self.path(oid, "state"), state, before=check_bound)
        return {**self.read(oid), "deduplicated": False}

    def update(self, oid, revision, status):
        self.guard()
        record = self.read(oid)
        req, prior = record["request"], record["state"]
        state = transition(req, prior, revision, status, self.clock())
        self.publish(self.path(oid, "state"), state, prior,
                     before=lambda: transition(req, prior, revision, status, self.clock()))
        return self.read(oid)


    def claim(self, oid, revision, worker_id, boot_id):
        self.guard()
        record = self.read(oid)
        req, prior = record["request"], record["state"]
        now = self.clock()
        need(prior["status"] == "queued" and prior["revision"] == revision, "claim-conflict")
        check_time(req, now)
        need(now >= timestamp(prior["updated_at"]), "clock-uncertain")
        state = validate_state({**prior, "status": "running", "revision": 2,
                                "updated_at": iso(now), "claim": {"worker_id": worker_id,
                                "boot_id": boot_id, "claimed_at": iso(now)}, "result": None}, req)
        self.publish(self.path(oid, "state"), state, prior, before=lambda: check_time(req, self.clock()))
        return self.read(oid)

    def finish(self, oid, claim, status, code, result=None, before=None):
        self.guard()
        record = self.read(oid)
        req, prior = record["request"], record["state"]
        need(prior["status"] == "running" and prior["claim"] == claim, "claim-conflict")
        now = self.clock()
        state = validate_state({**prior, "status": status, "revision": 3, "updated_at": iso(now),
                                "result_code": code, "result": result}, req)
        def verify():
            if status == "succeeded":
                check_time(req, self.clock())
                need(req["expected"] == expectation(self.catalog(), req["scope"]),
                     "desired-configuration-changed")
            if before:
                before()
        self.publish(self.path(oid, "state"), state, prior, before=verify)
        return self.read(oid)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare", help="Prepare a read-only reconciliation preview request; no writes")
    p.add_argument("--share")
    p.add_argument("--ttl", type=int, default=MAX_TTL)
    sub.add_parser("list")
    p = sub.add_parser("enqueue")
    p.add_argument("file", type=Path)
    p = sub.add_parser("get")
    p.add_argument("operation_id")
    for cmd in ("cancel", "expire"):
        p = sub.add_parser(cmd)
        p.add_argument("operation_id")
        p.add_argument("--expected-revision", type=int, required=True)
    args = parser.parse_args(argv)
    try:
        need(os.geteuid() == 0, "queue-requires-root")
        node = cm.check_standalone()
        with cm.local_writer_lock(LOCK):
            store = Store(DIRECTORY, node, cm.check_standalone,
                          lambda: cm.list_definitions(cm.DEFAULT_DIRECTORY))
            store.guard()
            if args.command == "prepare":
                data = {"request": prepare(store.catalog(), node, args.share, args.ttl)}
            elif args.command == "enqueue":
                data = store.enqueue(cm.read_json(args.file))
            elif args.command == "list":
                data = store.list()
            elif args.command == "get":
                data = store.read(args.operation_id)
            else:
                data = store.update(args.operation_id, args.expected_revision,
                                    "cancelled" if args.command == "cancel" else "expired")
            store.guard()
        print(json.dumps({"ok": True, "schema_version": 1, "node": node, **data},
                         separators=(",", ":")))
        return 0
    except cm.ConfigError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, separators=(",", ":")))
        return 1
    except (OSError, ValueError, OverflowError, RecursionError, TypeError):
        print(json.dumps({"ok": False, "error": "queue-unavailable"}, separators=(",", ":")))
        return 1


if __name__ == "__main__":
    sys.exit(main())
