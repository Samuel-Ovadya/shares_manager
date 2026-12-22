#!/usr/bin/env python3
"""Local credential provisioning evidence, never NAS authentication proof."""
import argparse
from contextlib import ExitStack
import getpass
import hashlib
import hmac
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import warnings

import config_manager as cm

BASE = Path("/etc/share_manager")
MAX_CREDENTIAL = 8192
LOCKS = (cm.LOCK_FILE, cm.LOCK_DIRECTORY / "registration.lock",
         cm.LOCK_DIRECTORY / "attachments.lock")


def need(condition, code):
    cm.require(condition, code)


def private_dir(path, create=False):
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    s = path.lstat()
    need(stat.S_ISDIR(s.st_mode) and s.st_uid == os.geteuid()
         and stat.S_IMODE(s.st_mode) == 0o700, "unsafe-credential-directory")


def signature(s):
    need(stat.S_ISREG(s.st_mode) and s.st_uid == os.geteuid()
         and stat.S_IMODE(s.st_mode) == 0o600 and s.st_nlink == 1,
         "unsafe-credential-file")
    need(0 < s.st_size <= MAX_CREDENTIAL, "invalid-credential-file-size")
    return {k: getattr(s, "st_" + k) for k in ("dev", "ino", "size", "mtime_ns", "ctime_ns")}


def protected_read(path, content=False):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        before = signature(os.fstat(f.fileno()))
        data = f.read(MAX_CREDENTIAL + 1) if content else None
        need(before == signature(os.fstat(f.fileno())) == signature(path.lstat()),
             "credential-file-changed")
        return before, data


def validate_secret(data):
    # Exact format produced by the existing CLI. Do not interpolate contents
    # into errors; values may contain '=' but not line/control injection.
    need(isinstance(data, bytes) and len(data) <= MAX_CREDENTIAL, "invalid-credential-format")
    parts = data.split(b"\n")
    need(len(parts) == 3 and parts[2] == b"" and parts[0].startswith(b"username=")
         and parts[1].startswith(b"password="), "invalid-credential-format")
    for value in (parts[0][9:], parts[1][9:]):
        need(bool(value) and not any(c < 32 or c == 127 for c in value),
             "invalid-credential-format")
    return data


def paths(record, base):
    cm.validate_share(record)
    sid = record["id"]
    return base / "credentials" / sid, base / "credential-bindings" / (sid + ".json")


def binding(record, node, metadata):
    return {"schema_version": 1, "node": node, "share_id": record["id"],
            "credential_ref": record["credential_ref"], "name": record["name"],
            "server": record["server"], "mount_point": record["mount_point"],
            "file": metadata}


def readiness(record, node, base=BASE):
    """Read only stat evidence and a non-secret private binding; no password read."""
    try:
        cred, manifest = paths(record, base)
        private_dir(base)
        private_dir(cred.parent)
        metadata, _ = protected_read(cred)
    except FileNotFoundError:
        return "missing"
    except (cm.ConfigError, OSError, ValueError, TypeError):
        return "invalid"
    try:
        private_dir(manifest.parent)
        _, payload = protected_read(manifest, True)
        actual = cm.strict_json(payload, MAX_CREDENTIAL)
        expected = binding(record, node, metadata)
        # Compare canonical JSON (also rejects bool/int equivalence).
        if json.dumps(actual, sort_keys=True) != json.dumps(expected, sort_keys=True):
            return "unverified"
        if protected_read(cred)[0] != metadata:
            return "unverified"
        return "provisioned"
    except FileNotFoundError:
        return "unverified"
    except (cm.ConfigError, OSError, ValueError, TypeError):
        return "invalid"


def publish_new(path, payload, *, replace=False):
    """Local atomic publication under caller-held locks."""
    temp = None
    try:
        fd, name = tempfile.mkstemp(prefix=".credential-", dir=path.parent)
        temp = Path(name)
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        if replace:
            os.replace(temp, path)
        else:
            os.link(temp, path, follow_symlinks=False)
            temp.unlink()
        temp = None
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def bind(record, node, mode, data=None, base=BASE):
    """Caller holds all infrastructure locks and verified local identity/absence."""
    need(mode in ("adopt", "provision"), "invalid-credential-operation")
    cred, manifest = paths(record, base)
    private_dir(base, create=mode == "provision")
    private_dir(cred.parent, create=mode == "provision")
    private_dir(manifest.parent, create=True)
    if mode == "adopt" and readiness(record, node, base) == "provisioned":
        return False
    need(not os.path.lexists(manifest), "binding-exists-review-required")
    if mode == "provision":
        need(not os.path.lexists(cred), "credential-exists-review-required")
        publish_new(cred, validate_secret(data))
    metadata, raw = protected_read(cred, True)
    validate_secret(raw)
    payload = (json.dumps(binding(record, node, metadata), sort_keys=True,
                          separators=(",", ":")) + "\n").encode()
    need(protected_read(cred)[0] == metadata, "credential-file-changed")
    publish_new(manifest, payload)
    need(readiness(record, node, base) == "provisioned", "credential-publication-unverified")
    return True


def update_snapshot(record, node, base=BASE):
    """Non-secret CAS evidence; allow repair of a stale or missing bound file."""
    cred, manifest = paths(record, base)
    for directory in (base, cred.parent, manifest.parent):
        private_dir(directory)
    manifest_metadata, payload = protected_read(manifest, True)
    actual = cm.strict_json(payload, MAX_CREDENTIAL)
    need(isinstance(actual, dict), "invalid-binding")
    previous = actual.get("file")
    need(isinstance(previous, dict) and set(previous) == {"dev", "ino", "size", "mtime_ns", "ctime_ns"}
         and all(type(v) is int for v in previous.values()), "invalid-binding")
    need(actual == binding(record, node, previous)
         and type(actual.get("schema_version")) is int, "binding-identity-mismatch")
    try:
        metadata, _ = protected_read(cred)
    except FileNotFoundError:
        metadata = None
    # Only file metadata and the immutable binding identity enter this digest.
    # It is an optimistic concurrency token, NOT a password hash or authentication proof.
    evidence = {"binding": actual, "manifest_stat": manifest_metadata, "credential_stat": metadata}
    token = hashlib.sha256(json.dumps(evidence, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return token, metadata


def update_token(record, node, base=BASE):
    try:
        return update_snapshot(record, node, base)[0]
    except (cm.ConfigError, OSError, ValueError, TypeError):
        return None


def update(record, node, data, expected, base=BASE):
    """Explicit replacement only: no service, mount, or guest changes."""
    data = validate_secret(data)
    cred, manifest = paths(record, base)
    token, metadata = update_snapshot(record, node, base)
    need(isinstance(expected, str) and hmac.compare_digest(token, expected),
         "credential-state-changed")
    # Recheck before writing; the infrastructure locks serialize cooperating writers.
    need(update_snapshot(record, node, base)[0] == token, "credential-state-changed")
    publish_new(cred, data, replace=metadata is not None)
    new_metadata, raw = protected_read(cred, True)
    need(raw == data, "credential-publication-unverified")
    payload = (json.dumps(binding(record, node, new_metadata), sort_keys=True,
                          separators=(",", ":")) + "\n").encode()
    publish_new(manifest, payload, replace=True)
    need(readiness(record, node, base) == "provisioned", "credential-publication-unverified")
    return True


def assigned_record(sid, node):
    need(cm.matches(cm.ID, sid), "invalid-share-id")
    records = cm.list_definitions(cm.DEFAULT_DIRECTORY)
    record = next((r for r in records if r["id"] == sid), None)
    need(record is not None and cm.effective_policy(record, node, {node}) is not None,
         "share-not-assigned")
    return record


def perform(sid, mode, data=None, expected=None, *, clustered=False,
            expected_node=None, expected_revision=None):
    import watcher
    need(os.geteuid() == 0, "credential-command-requires-root")
    if clustered:
        import cluster_catalog as cc
        scope=cc.scope()
        need(scope.mode=="clustered","cluster-only")
        def check_node():
            need(cc.scope()==scope,"deployment-changed")
            return scope.node
        deployment_mode="clustered"
    else:
        check_node=cm.check_standalone
        deployment_mode="standalone"
    node = check_node()
    need(expected_node is None or expected_node == node, "wrong-target-node")
    if mode == "status":
        record = assigned_record(sid, node)
        need(expected_revision is None or record["revision"] == expected_revision,
             "desired-configuration-changed")
        return {"readiness": readiness(record, node),
                "update_token": update_token(record, node), "authentication_verified": False}
    with ExitStack() as stack:
        for path in LOCKS:
            stack.enter_context(cm.local_writer_lock(path))
        need(check_node() == node, "deployment-changed")
        record = assigned_record(sid, node)
        need(expected_revision is None or record["revision"] == expected_revision,
             "desired-configuration-changed")
        observation = watcher.observe()
        rows = [r for r in observation["shares"] if r["id"] == sid]
        need(observation["node"] == node and observation["mode"] == deployment_mode
             and observation["warning_count"] == 0 and len(rows) == 1
             and rows[0]["assignment"] == "assigned", "share-observation-unverified")
        row = rows[0]
        if mode in ("adopt", "update"):
            need(row["registration"] == "present" and row["identity_matches"] is True
                 and "identity-conflict" not in row["findings"], "local-registration-not-verified")
        else:
            need(row["registration"] == "absent" and observation["inventory_complete_for_absence"]
                 and row["findings"] == ["missing-registration"], "local-absence-not-verified")
        need(check_node() == node and assigned_record(sid, node) == record,
             "desired-configuration-changed")
        changed = (update(record, node, data, expected) if mode == "update"
                   else bind(record, node, mode, data))
        return {"readiness": "provisioned", "authentication_verified": False, "changed": changed}


def prompt_secret():
    need(sys.stdin.isatty(), "interactive-terminal-required")
    username = input("SMB username: ")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        password = getpass.getpass("SMB password: ")
    return validate_secret(("username=" + username + "\npassword=" + password + "\n").encode())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("status", "adopt", "provision", "update"))
    parser.add_argument("share_id")
    parser.add_argument("--stdin", action="store_true", help="Read bounded credential record from a private input stream")
    parser.add_argument("--expected-token", help="Non-secret update token from status")
    parser.add_argument("--clustered", action="store_true", help="Explicitly provision node-local credentials in a quorate cluster")
    args = parser.parse_args()
    try:
        need(os.geteuid() == 0, "credential-command-requires-root")
        need(cm.matches(cm.ID, args.share_id), "invalid-share-id")
        if args.clustered:
            import cluster_catalog as cc
            scope=cc.scope()
            need(scope.mode=="clustered","cluster-only")
            assigned_record(args.share_id,scope.node)
        else:
            assigned_record(args.share_id, cm.check_standalone())
        need(not args.stdin or args.command in ("provision", "update"), "invalid-input-mode")
        need((args.expected_token is not None) == (args.command == "update"), "update-token-required")
        if args.command == "update":
            need(len(args.expected_token) == 64 and all(c in "0123456789abcdef" for c in args.expected_token),
                 "invalid-update-token")
        data = None
        if args.command in ("provision", "update"):
            data = (validate_secret(sys.stdin.buffer.read(MAX_CREDENTIAL + 1))
                    if args.stdin else prompt_secret())
        result = perform(args.share_id, args.command, data, args.expected_token, clustered=args.clustered)
        print(json.dumps({"ok": True, "schema_version": 1, "share_id": args.share_id, **result}))
        return 0
    except (cm.ConfigError, OSError, ValueError, EOFError, getpass.GetPassWarning, KeyboardInterrupt):
        # Fixed codes only; never print exception details, secrets or file metadata.
        print(json.dumps({"ok": False, "schema_version": 1,
                          "error": "credential-operation-blocked-or-unverified"}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
