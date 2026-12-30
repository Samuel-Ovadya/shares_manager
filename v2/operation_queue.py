#!/usr/bin/env python3
"""Standalone queue metadata, explicit startup approval and worker claims."""
import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import tempfile

import config_manager as cm
import watcher
import startup_guard
import startup_apply
import share_apply
import attachment_apply
import attachment_manager as am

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
WORKER_CODES = {"succeeded": {"preview-generated", "startup-already-consistent", "startup-policy-reconciled"},
                "blocked": {"configuration-changed", "request-expired", "preview-too-large", "startup-preconditions-failed"},
                "failed": {"observation-unavailable"},
                "uncertain": {"abandoned-claim", "startup-outcome-uncertain"}}
SHARE_CODES = {
    "share-register": {"succeeded": {"share-registered", "share-already-registered"},
                       "blocked": {"share-preconditions-failed", "credential-not-provisioned"},
                       "uncertain": {"share-outcome-uncertain", "abandoned-claim"}},
    "share-mount": {"succeeded": {"share-mounted", "share-already-mounted"},
                    "blocked": {"share-preconditions-failed", "credential-not-provisioned"},
                    "failed": {"access-denied", "credential-missing", "mount-failed"},
                    "uncertain": {"share-outcome-uncertain", "abandoned-claim"}},
    "share-unmount": {"succeeded": {"share-unmounted", "share-already-unmounted"},
                      "blocked": {"share-preconditions-failed", "share-dependency-not-cleared"},
                      "failed": {"unmount-failed"},
                      "uncertain": {"share-outcome-uncertain", "abandoned-claim"}},
    "share-remove": {"succeeded": {"share-removed", "share-already-removed"},
                     "blocked": {"share-preconditions-failed", "share-dependency-not-cleared"},
                     "uncertain": {"share-outcome-uncertain", "abandoned-claim"}},
}
ATTACH_CODES = {
    "attachment-register": {"succeeded": {"attachment-registered","attachment-already-registered"}},
    "attachment-attach": {"succeeded": {"attachment-attached","attachment-already-attached"}},
    "attachment-restart-attach": {"succeeded": {"attachment-attached-and-started"}},
    "attachment-stage": {"succeeded": {"attachment-staged"}},
    "attachment-cancel-pending": {"succeeded": {"attachment-pending-cancelled"}},
    "attachment-detach": {"succeeded": {"attachment-detached","attachment-already-detached"}},
    "attachment-remove": {"succeeded": {"attachment-removed"}},
    "attachment-enable-startup": {"succeeded": {"attachment-startup-enabled","attachment-startup-already-enabled"}},
    "attachment-disable-startup": {"succeeded": {"attachment-startup-disabled","attachment-startup-already-disabled"}},
}
for codes in ATTACH_CODES.values():
    codes.update(blocked={"attachment-preconditions-failed"} | attachment_apply.BLOCK_REASONS,
                 uncertain={"attachment-outcome-uncertain","abandoned-claim"})
ACTION_CODES = {**SHARE_CODES, **ATTACH_CODES}
MUTATING_ACTIONS = share_apply.ACTIONS | attachment_apply.ACTIONS

for codes in ACTION_CODES.values():
    for status, values in codes.items():
        WORKER_CODES[status].update(values)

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
    need(isinstance(req, dict) and set(req) in (REQUEST_FIELDS, REQUEST_FIELDS | {"approval"}, REQUEST_FIELDS | {"file_mode"}), "invalid-request-fields")
    need(type(req["schema_version"]) is int and req["schema_version"] == 1, "invalid-schema")
    need(cm.matches(cm.ID, req["operation_id"]) and cm.matches(cm.NODE, req["target_node"]),
         "invalid-operation-identity")
    kind = req["operation_type"]
    need(kind in ("reconcile-preview", "reconcile-apply", *MUTATING_ACTIONS), "unsupported-operation")
    need(("approval" in req) == (kind == "reconcile-apply"), "invalid-approval-fields")
    need(req["actor"] == "local-root", "invalid-actor")
    scope, expected = req["scope"], req["expected"]
    if "file_mode" in req:
        need(kind == "share-mount" and isinstance(scope, dict) and scope.get("kind") == "share"
             and isinstance(req["file_mode"], str) and req["file_mode"] in share_apply.FILE_MODES,
             "invalid-file-mode")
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
    elif scope.get("kind") == "attachment":
        need(set(scope)=={"kind","share_id","attachment_id"}
             and cm.matches(cm.ID,scope["share_id"]) and cm.matches(cm.ID,scope["attachment_id"])
             and set(expected)=={"share_revision","share_digest","attachment_revision","attachment_digest"}
             and all(type(expected[k]) is int and 1<=expected[k]<=2**53-1
                     for k in ("share_revision","attachment_revision"))
             and all(cm.matches(SHA,expected[k]) for k in ("share_digest","attachment_digest")),
             "invalid-attachment-scope")
    else:
        raise cm.ConfigError("invalid-scope")
    need((scope["kind"] == "attachment") == (kind in attachment_apply.ACTIONS or (kind == "share-mount" and scope["kind"] == "attachment")), "invalid-attachment-action-scope")
    if kind in share_apply.ACTIONS:
        need(scope["kind"] == "share" or (kind == "share-mount" and scope["kind"] == "attachment"), "action-requires-share-scope")
    if kind == "reconcile-apply":
        need(scope["kind"] == "share", "apply-requires-share-scope")
        approval = req["approval"]
        need(isinstance(approval, dict) and set(approval) == {"preview_id", "preview_digest", "snapshot"}
             and cm.matches(cm.ID, approval["preview_id"])
             and approval["preview_id"] != req["operation_id"]
             and cm.matches(SHA, approval["preview_digest"]), "invalid-approval")
        snapshot = startup_apply.validate_snapshot(approval["snapshot"], req["target_node"], scope["share_id"])
        need(snapshot["state"]["desired_revision"] == expected["share_revision"], "approval-revision-mismatch")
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
    if status == "reviewed":
        # Explicit operator release of an uncertain effect reservation. Keep
        # original claim and outcome code; do not represent review as success.
        need(set(state) == WORKER_FIELDS and type(state["revision"]) is int and state["revision"] == 4
             and req["operation_type"] in MUTATING_ACTIONS | {"reconcile-apply"},
             "invalid-reviewed-effect")
        validate_state({**state, "status":"uncertain", "revision":3}, req)
        return state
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
            action = req["operation_type"]
            if action in MUTATING_ACTIONS:
                code = state["result_code"]
                need(code in ACTION_CODES[action].get(status, set()), "operation-result-mismatch")
                key = "attachment_id" if action in attachment_apply.ACTIONS else "share_id"
                result = state["result"]
                if status == "succeeded":
                    need(isinstance(result, dict) and set(result) == {key, "changed"}
                         and result[key] == req["scope"][key]
                         and type(result["changed"]) is bool
                         and result["changed"] == (code in {"share-registered", "share-mounted", "share-unmounted", "share-removed",
                                                           "attachment-registered","attachment-attached","attachment-detached","attachment-removed",
                                                           "attachment-startup-enabled","attachment-startup-disabled","attachment-attached-and-started","attachment-staged","attachment-pending-cancelled"}),
                         "invalid-share-action-result")
                else:
                    need(result is None, "unexpected-worker-result")
                return state
            # New action-specific codes must not be accepted for old requests.
            need(state["result_code"] not in ({c for codes in ACTION_CODES.values()
                 for values in codes.values() for c in values} - {"abandoned-claim"}),
                 "operation-result-mismatch")
            is_apply = action == "reconcile-apply"
            need(state["result_code"] not in ({"preview-generated", "configuration-changed",
                 "observation-unavailable", "preview-too-large"} if is_apply else
                 {"startup-already-consistent", "startup-policy-reconciled",
                  "startup-preconditions-failed", "startup-outcome-uncertain"}), "operation-result-mismatch")
            if status == "succeeded":
                if is_apply:
                    expected = startup_apply.result_for(req["approval"]["snapshot"])
                    result = state["result"]
                    need(isinstance(result, dict) and type(result.get("changed")) is bool
                         and type(result.get("desired_revision")) is int and result == expected
                         and state["result_code"] == ("startup-policy-reconciled" if expected["changed"]
                                                      else "startup-already-consistent"), "invalid-apply-result")
                else:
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


def expectation(records, scope, attachments=None):
    cm.validate_collection(records)
    if scope["kind"] == "node":
        return {"catalog_fingerprint": watcher.fingerprint(records)}
    record = next((r for r in records if r["id"] == scope["share_id"]), None)
    need(record is not None, "share-not-found")
    result = {"share_revision": record["revision"], "share_digest": digest(record)}
    if scope["kind"] == "attachment":
        items=am.list_definitions() if attachments is None else attachments
        am.validate_collection(items)
        item=next((r for r in items if r["id"]==scope["attachment_id"]),None)
        need(item is not None and item["share_id"]==scope["share_id"],"attachment-not-found")
        result.update(attachment_revision=item["revision"],attachment_digest=digest(item))
    return result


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


def prepare_action(records, node, action, share_id, ttl=MAX_TTL, now=None, *, file_mode=None):
    need(action in share_apply.ACTIONS and cm.matches(cm.ID, share_id), "invalid-share-action")
    req = prepare(records, node, share_id, ttl=ttl, now=now)
    req["operation_type"] = action
    if file_mode is not None:
        req["file_mode"] = file_mode
    return validate_request(req)


def prepare_attachment(records, attachments, node, action, aid, ttl=MAX_TTL, now=None):
    need(action in attachment_apply.ACTIONS and cm.matches(cm.ID,aid),"invalid-attachment-action")
    item=next((r for r in attachments if r["id"]==aid),None)
    need(item is not None,"attachment-not-found")
    req=prepare(records,node,item["share_id"],ttl=ttl,now=now)
    req["operation_type"]=action
    req["scope"]={"kind":"attachment","share_id":item["share_id"],"attachment_id":aid}
    req["expected"]=expectation(records,req["scope"],attachments)
    return validate_request(req)


def prepare_migration_mount(records, attachments, node, aid):
    item = next((r for r in attachments if r["id"] == aid), None)
    need(item is not None and item["desired_attached"] and "allowed_nodes" in item
         and am.allowed_on(item,node),"migration-mount-not-allowed")
    req = prepare_action(records,node,"share-mount",item["share_id"],ttl=30)
    req["scope"] = {"kind":"attachment","share_id":item["share_id"],"attachment_id":aid}
    req["expected"] = expectation(records,req["scope"],attachments)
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
    def __init__(self, root, node, recheck, catalog, clock=utcnow, attachments=am.list_definitions):
        need(cm.matches(cm.NODE, node), "invalid-node")
        self.root, self.node = root, node
        self.directory = root / node
        self.recheck, self.catalog, self.clock = recheck, catalog, clock
        self.attachments=attachments

    def expected(self,scope):
        return expectation(self.catalog(),scope,self.attachments() if scope["kind"]=="attachment" else None)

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

    def verify_preview(self, req):
        approval = req["approval"]
        preview = self.read(approval["preview_id"])
        prior, outcome = preview["request"], preview["state"]
        need(prior["operation_type"] == "reconcile-preview" and outcome["status"] == "succeeded",
             "preview-not-successful")
        plan = outcome["result"]
        need(plan["plan_digest"] == approval["preview_digest"]
             and plan["catalog_fingerprint"] == approval["snapshot"]["state"]["catalog_fingerprint"]
             and plan["warning_count"] == 0, "preview-binding-mismatch")
        need(timestamp(req["expires_at"]) <= timestamp(prior["expires_at"])
             and timestamp(req["requested_at"]) >= timestamp(outcome["updated_at"]), "preview-approval-time")
        sid = req["scope"]["share_id"]
        rows = [row for row in plan["items"] if row["kind"] == "share" and row["id"] == sid]
        snap = approval["snapshot"]
        candidate = ("enable-startup-after-verification" if snap["state"]["desired_startup"] == "enabled"
                     else "review-startup-only-disable")
        need(len(rows) == 1 and rows[0]["desired_revision"] == snap["state"]["desired_revision"],
             "preview-share-mismatch")
        row = rows[0]
        if snap["disposition"] == "consistent":
            need(row["disposition"] == "consistent" and not row["findings"]
                 and not row["candidate_actions"], "preview-state-mismatch")
        else:
            need(row["disposition"] == "review-required" and row["findings"] == ["startup-policy-drift"]
                 and row["candidate_actions"] == [candidate], "preview-state-mismatch")

    def prepare_apply(self, preview_id, snapshot, ttl=MAX_TTL):
        need(type(ttl) is int and 1 <= ttl <= MAX_TTL, "invalid-request-lifetime")
        prior = self.read(preview_id)
        now = self.clock()
        limit = min(ttl, int((timestamp(prior["request"]["expires_at"]) - now).total_seconds()))
        need(limit >= 1, "preview-expired")
        sid = snapshot["state"]["share_id"]
        req = prepare(self.catalog(), self.node, sid, ttl=limit, now=now)
        req["operation_type"] = "reconcile-apply"
        need(prior["request"]["operation_type"] == "reconcile-preview"
             and prior["state"]["status"] == "succeeded", "preview-not-successful")
        req["approval"] = {"preview_id": preview_id,
                           "preview_digest": prior["state"]["result"]["plan_digest"],
                           "snapshot": snapshot}
        validate_request(req)
        self.verify_preview(req)
        need(snapshot["state"]["catalog_fingerprint"] == watcher.fingerprint(self.catalog()),
             "desired-configuration-changed")
        return req

    def enqueue(self, req, approval_digest=None):
        validate_request(req)
        self.guard()
        is_apply = req["operation_type"] == "reconcile-apply"
        need(not (is_apply or req["operation_type"] in MUTATING_ACTIONS)
             or approval_digest == digest(req), "explicit-approval-required")
        need(req["target_node"] == self.node, "wrong-target-node")
        oid = req["operation_id"]
        if self.available() and (os.path.lexists(self.path(oid, "request"))
                                 or os.path.lexists(self.path(oid, "state"))):
            record = self.read(oid)
            need(record["request"] == req, "operation-id-conflict")
            return {**record, "deduplicated": True}
        check_time(req, self.clock())
        need(req["expected"] == self.expected(req["scope"]),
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
            if is_apply:
                self.verify_preview(req)
                need(req["approval"]["snapshot"]["state"]["catalog_fingerprint"]
                     == watcher.fingerprint(self.catalog()), "desired-configuration-changed")
            need(req["expected"] == self.expected(req["scope"]),
                 "desired-configuration-changed")
        check_bound()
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

    def review_effect(self, oid, revision):
        self.guard()
        rec = self.read(oid)
        req, prior = rec["request"], rec["state"]
        need(prior["status"] == "uncertain" and prior["revision"] == revision
             and req["operation_type"] in MUTATING_ACTIONS | {"reconcile-apply"},
             "not-an-uncertain-effect")
        now = self.clock()
        need(now >= timestamp(prior["updated_at"]), "clock-uncertain")
        state = validate_state({**prior, "status":"reviewed", "revision":4, "updated_at":iso(now)}, req)
        self.publish(self.path(oid, "state"), state, prior)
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
            if status == "succeeded" and req["operation_type"] == "reconcile-preview":
                check_time(req, self.clock())
                need(req["expected"] == self.expected(req["scope"]),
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
    p = sub.add_parser("prepare-apply", help="Prepare one startup-policy apply from a successful preview")
    p.add_argument("preview_id")
    p.add_argument("--share", required=True)
    p.add_argument("--ttl", type=int, default=MAX_TTL)
    p = sub.add_parser("prepare-action", help="Prepare an explicit single-share lifecycle action")
    p.add_argument("action", choices=sorted(share_apply.ACTIONS))
    p.add_argument("--share", required=True)
    p.add_argument("--ttl", type=int, default=MAX_TTL)
    p=sub.add_parser("prepare-attachment-action",help="Prepare an explicit single-attachment action")
    p.add_argument("action",choices=sorted(attachment_apply.ACTIONS))
    p.add_argument("--attachment",required=True)
    p.add_argument("--ttl",type=int,default=MAX_TTL)
    sub.add_parser("list")
    p = sub.add_parser("enqueue")
    p.add_argument("file", type=Path)
    p.add_argument("--approve-digest")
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
        snapshot = startup_guard.inspect(args.share) if args.command == "prepare-apply" else None
        with cm.local_writer_lock(LOCK):
            store = Store(DIRECTORY, node, cm.check_standalone,
                          lambda: cm.list_definitions(cm.DEFAULT_DIRECTORY))
            store.guard()
            if args.command == "prepare":
                data = {"request": prepare(store.catalog(), node, args.share, args.ttl)}
            elif args.command == "prepare-action":
                request = prepare_action(store.catalog(), node, args.action, args.share, args.ttl)
                data = {"request": request, "approval_digest": digest(request)}
            elif args.command == "prepare-attachment-action":
                items=store.attachments()
                item=next((r for r in items if r["id"]==args.attachment),None)
                need(item is not None and am.owner(item,am.guest_owners())==node,"guest-owner-not-local")
                request=prepare_attachment(store.catalog(),items,node,args.action,args.attachment,args.ttl)
                data={"request":request,"approval_digest":digest(request)}
            elif args.command == "prepare-apply":
                request = store.prepare_apply(args.preview_id, snapshot, args.ttl)
                data = {"request": request, "approval_digest": digest(request)}
            elif args.command == "enqueue":
                data = store.enqueue(cm.read_json(args.file), args.approve_digest)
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
    except (OSError, ValueError, OverflowError, RecursionError, TypeError, subprocess.SubprocessError):
        print(json.dumps({"ok": False, "error": "queue-unavailable"}, separators=(",", ":")))
        return 1


if __name__ == "__main__":
    sys.exit(main())
