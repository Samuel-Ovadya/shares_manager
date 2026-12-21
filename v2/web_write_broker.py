#!/usr/bin/env python3
"""Narrow standalone web-write adapter. No shell, credentials or guest changes.

The network-facing HTTP integration must explicitly enable this separate socket.
All queue effects remain executed by the existing independent worker.
"""
import json
import os
import pwd
import socket
import time

import config_manager as cm
import operation_queue as q
import node_api_protocol as protocol
from node_api_broker import authorized
from queue_worker import production_store
import startup_guard

MAX_REQUEST = 32768
SHARE_ACTIONS = frozenset(("share-register", "share-mount", "share-unmount"))
QUEUE_TYPES = SHARE_ACTIONS | {"reconcile-preview", "reconcile-apply"}
COMMANDS = {
    "catalog": set(),
    "create-share": {"share_id", "name", "server", "policy"},
    "set-policy": {"share_id", "expected_revision", "policy"},
    "prepare-action": {"share_id", "expected_revision", "action"},
    "prepare-preview": {"share_id", "expected_revision"},
    "prepare-startup-apply": {"share_id", "expected_revision", "preview_id"},
    "enqueue": {"request", "approval_digest"},
    "get-operation": {"operation_id"},
    "list-operations": set(),
}


def need(ok, code):
    cm.require(ok, code)


def validate(message):
    need(isinstance(message, dict) and isinstance(message.get("command"), str),
         "invalid-command")
    cmd = message["command"]
    need(cmd in COMMANDS and set(message) == {"command", "node"} | COMMANDS[cmd],
         "invalid-command-fields")
    need(cm.matches(cm.NODE, message["node"]), "invalid-node")
    for key in ("share_id", "operation_id", "preview_id"):
        if key in message:
            need(cm.matches(cm.ID, message[key]), "invalid-id")
    if "expected_revision" in message:
        rev = message["expected_revision"]
        need(type(rev) is int and 1 <= rev < 2**53-1, "invalid-revision")
    if "policy" in message:
        need(isinstance(message["policy"], str) and message["policy"] in cm.POLICIES,
             "invalid-policy")
    if cmd == "prepare-action":
        need(isinstance(message["action"], str) and message["action"] in SHARE_ACTIONS,
             "invalid-share-action")
    if cmd == "enqueue":
        req = q.validate_request(message["request"])
        need(req["operation_type"] in QUEUE_TYPES and req["scope"]["kind"] == "share",
             "operation-not-allowed")
        need(cm.matches(q.SHA, message["approval_digest"]) and
             message["approval_digest"] == q.digest(req), "explicit-approval-required")
        need(req["target_node"] == message["node"], "wrong-target-node")
    return cmd


def current(records, sid, revision):
    record = next((r for r in records if r["id"] == sid), None)
    need(record is not None, "share-not-found")
    need(record["revision"] == revision, "desired-configuration-changed")
    return record


def create_record(message, node):
    sid = message["share_id"]
    name = message["name"]
    need(cm.matches(cm.NAME, name) and name not in (".", "..") and not name.startswith("--"),
         "invalid-share-name")
    need(cm.valid_server(message["server"]), "invalid-nas-server")
    return cm.validate_share({
        "schema_version": 1, "revision": 1, "id": sid, "name": name,
        "protocol": "smb", "server": message["server"], "credential_ref": sid,
        "mount_point": "/mnt/nas/" + name + "-" + sid,
        "distribution": "selected-nodes", "default_mount_policy": "on-demand",
        "nodes": {node: {"mount_policy": message["policy"]}},
    })


def policy_record(record, node, policy):
    need(cm.effective_policy(record, node, {node}) is not None, "share-not-assigned")
    return cm.validate_share({**record, "revision": record["revision"] + 1,
                              "nodes": {**record["nodes"], node: {"mount_policy": policy}}})


def public_record(record):
    return {k: v for k, v in record.items() if k != "credential_ref"}


def dispatch(message, *, check_node=cm.check_standalone,
             catalog=lambda: cm.list_definitions(cm.DEFAULT_DIRECTORY),
             publish=cm.apply_standalone, open_store=production_store,
             inspect_startup=startup_guard.inspect):
    cmd = validate(message)
    node = check_node()
    need(node == message["node"], "wrong-target-node")
    if cmd == "catalog":
        return {"shares": [public_record(r) for r in catalog()]}
    if cmd == "create-share":
        record = create_record(message, node)
        # Creation changes desired metadata only. No provision/register/mount.
        return {"share": public_record(publish(record, 0))}
    if cmd == "set-policy":
        record = current(catalog(), message["share_id"], message["expected_revision"])
        candidate = policy_record(record, node, message["policy"])
        return {"share": public_record(publish(candidate, record["revision"]))}
    # Startup inspection acquires its own locks; never hold the queue lock during it.
    snapshot = (inspect_startup(message["share_id"])
                if cmd == "prepare-startup-apply" else None)
    with open_store() as store:
        need(store.node == node, "deployment-changed")
        if cmd == "get-operation":
            return {"operation": store.read(message["operation_id"])}
        if cmd == "list-operations":
            listing = store.list()
            records = sorted(listing["operations"], key=lambda r: r["state"]["updated_at"], reverse=True)
            return {"operations": [{"request": {k: r["request"][k] for k in
                        ("operation_id", "operation_type", "scope", "target_node")},
                        "state": {k: r["state"][k] for k in
                        ("status", "revision", "result_code", "updated_at")}}
                        for r in records[:50]], "error_count": len(listing["errors"])}
        if cmd == "enqueue":
            return {"operation": store.enqueue(message["request"], message["approval_digest"])}
        records = store.catalog()
        record = current(records, message["share_id"], message["expected_revision"])
        need(cm.effective_policy(record, node, {node}) is not None, "share-not-assigned")
        if cmd == "prepare-action":
            req = q.prepare_action(records, node, message["action"], record["id"])
        elif cmd == "prepare-preview":
            req = q.prepare(records, node, record["id"])
        else:
            req = store.prepare_apply(message["preview_id"], snapshot)
        return {"request": req, "approval_digest": q.digest(req)}


def read_message(conn):
    deadline = time.monotonic() + 2
    raw = bytearray()
    while True:
        remaining = deadline-time.monotonic()
        need(remaining > 0, "request-timeout")
        conn.settimeout(remaining)
        part = conn.recv(min(4096, MAX_REQUEST+1-len(raw)))
        if not part:
            return cm.strict_json(bytes(raw), MAX_REQUEST)
        raw.extend(part)
        need(len(raw) <= MAX_REQUEST, "request-too-large")


def handle(conn, uid, run=dispatch):
    if not authorized(conn, uid):
        return
    try:
        result = {"ok": True, "schema_version": 1, **run(read_message(conn))}
    except cm.ConfigError:
        # Existing validators may include implementation details; never relay them.
        result = {"ok": False, "schema_version": 1, "error": "request-rejected-or-conflict"}
    except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
        result = {"ok": False, "schema_version": 1, "error": "write-broker-unavailable"}
    try:
        conn.settimeout(5)
        conn.sendall(protocol.encode(result))
    except (OSError, ValueError, TypeError, RecursionError, OverflowError):
        return


def main():
    if os.geteuid() != 0:
        return 1
    uid = pwd.getpwnam("pveshare-api").pw_uid
    if uid == 0:
        return 1
    with socket.socket(fileno=0) as conn:
        handle(conn, uid)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
