#!/usr/bin/env python3
"""Local credential provisioning evidence, never NAS authentication proof."""
import argparse
from contextlib import ExitStack
import getpass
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


def publish_new(path, payload):
    """Local atomic no-clobber publication. Partial outcomes require review."""
    temp = None
    try:
        fd, name = tempfile.mkstemp(prefix=".credential-", dir=path.parent)
        temp = Path(name)
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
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


def assigned_record(sid, node):
    need(cm.matches(cm.ID, sid), "invalid-share-id")
    records = cm.list_definitions(cm.DEFAULT_DIRECTORY)
    record = next((r for r in records if r["id"] == sid), None)
    need(record is not None and cm.effective_policy(record, node, {node}) is not None,
         "share-not-assigned")
    return record


def perform(sid, mode, data=None):
    import watcher
    need(os.geteuid() == 0, "credential-command-requires-root")
    node = cm.check_standalone()
    if mode == "status":
        return {"readiness": readiness(assigned_record(sid, node), node),
                "authentication_verified": False}
    with ExitStack() as stack:
        for path in LOCKS:
            stack.enter_context(cm.local_writer_lock(path))
        need(cm.check_standalone() == node, "deployment-changed")
        record = assigned_record(sid, node)
        observation = watcher.observe()
        rows = [r for r in observation["shares"] if r["id"] == sid]
        need(observation["node"] == node and observation["mode"] == "standalone"
             and observation["warning_count"] == 0 and len(rows) == 1
             and rows[0]["assignment"] == "assigned", "share-observation-unverified")
        row = rows[0]
        if mode == "adopt":
            need(row["registration"] == "present" and row["identity_matches"] is True
                 and "identity-conflict" not in row["findings"], "local-registration-not-verified")
        else:
            need(row["registration"] == "absent" and observation["inventory_complete_for_absence"]
                 and row["findings"] == ["missing-registration"], "local-absence-not-verified")
        need(cm.check_standalone() == node and assigned_record(sid, node) == record,
             "desired-configuration-changed")
        changed = bind(record, node, mode, data)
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
    parser.add_argument("command", choices=("status", "adopt", "provision"))
    parser.add_argument("share_id")
    args = parser.parse_args()
    try:
        need(os.geteuid() == 0, "credential-command-requires-root")
        need(cm.matches(cm.ID, args.share_id), "invalid-share-id")
        assigned_record(args.share_id, cm.check_standalone())
        data = prompt_secret() if args.command == "provision" else None
        result = perform(args.share_id, args.command, data)
        print(json.dumps({"ok": True, "schema_version": 1, "share_id": args.share_id, **result}))
        return 0
    except (cm.ConfigError, OSError, ValueError, EOFError, getpass.GetPassWarning, KeyboardInterrupt):
        # Fixed codes only; never print exception details, secrets or file metadata.
        print(json.dumps({"ok": False, "schema_version": 1,
                          "error": "credential-operation-blocked-or-unverified"}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
