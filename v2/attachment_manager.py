#!/usr/bin/env python3
"""Revisioned desired attachment catalog; no guest or systemd mutations."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import posixpath
import re
import sys
import stat
import tempfile
import unicodedata

import config_manager as cm
import guest_identity as gi

DIRECTORY = cm.PVE_ROOT / "share-manager" / "attachment-definitions"
VMID = re.compile(r"[1-9][0-9]{0,8}")
FIELDS = {"schema_version", "revision", "id", "share_id", "type", "vmid",
          "subdir", "guest_path", "desired_attached", "startup_enabled"}
IDENTITY = ("id", "share_id", "type", "vmid", "subdir", "guest_path")
need = cm.require
CLEANUP_ACTIONS = {"attachment-detach", "attachment-disable-startup", "attachment-remove", "attachment-cancel-pending"}


def valid_subdir(value):
    return isinstance(value, str) and len(value) <= 4096 and (
        value == "" or (not value.startswith("/") and posixpath.normpath(value) == value
        and all(p not in ("", ".", "..") for p in value.split("/"))
        and not any(unicodedata.category(c).startswith("C") or c in ",\\" for c in value)))


def secure_guest_path(path, kind):
    # Legacy unsafe paths remain readable for cleanup, never for new mounts.
    return (kind=="vm" and path=="") or (cm.valid_path(path) and path.startswith("/mnt/"))


def validate(record):
    need(isinstance(record, dict) and FIELDS <= set(record) <= FIELDS | {"allowed_nodes", "guest_instance"}, "invalid-attachment-fields")
    need(type(record["schema_version"]) is int and record["schema_version"] == 1
         and type(record["revision"]) is int and 1 <= record["revision"] <= 2**53 - 1,
         "invalid-attachment-revision")
    need(cm.matches(cm.ID, record["id"]) and cm.matches(cm.ID, record["share_id"])
         and record["type"] in ("lxc", "vm") and cm.matches(VMID, record["vmid"]),
         "invalid-attachment-identity")
    need(valid_subdir(record["subdir"]), "invalid-attachment-subdir")
    need(cm.valid_path(record["guest_path"]) or
         (record["type"] == "vm" and record["guest_path"] == ""), "invalid-guest-path")
    need(type(record["desired_attached"]) is bool and type(record["startup_enabled"]) is bool
         and (not record["startup_enabled"] or record["desired_attached"]), "invalid-attachment-policy")
    if "guest_instance" in record:
        need(cm.matches(gi.INSTANCE,record["guest_instance"]), "invalid-guest-instance")
    if "allowed_nodes" in record:
        nodes = record["allowed_nodes"]
        need(isinstance(nodes, list) and 1 <= len(nodes) <= 256
             and all(cm.matches(cm.NODE, n) for n in nodes)
             and nodes == sorted(set(nodes)), "invalid-attachment-nodes")
    return record


def allowed_on(record, node):
    return "allowed_nodes" not in record or node in record["allowed_nodes"]


def check_placement(record, share, node, eligible):
    need(share is not None and cm.effective_policy(share, node, eligible) is not None,
         "share-not-assigned")
    if "allowed_nodes" in record:
        need(node in record["allowed_nodes"] and all(
            cm.effective_policy(share, n, eligible) is not None
            for n in record["allowed_nodes"]), "attachment-nodes-not-assigned")


def guest_catalog(roster, eligible, root=cm.PVE_ROOT):
    """Expose only guest IDs, names, owners and types, never raw config."""
    result = []
    for vmid, (node, kind) in sorted(roster.items(), key=lambda item: int(item[0])):
        if node not in eligible:
            continue
        path = root / "nodes" / node / ("lxc" if kind == "lxc" else "qemu-server") / (vmid + ".conf")
        name = ""
        prefix = "hostname:" if kind == "lxc" else "name:"
        try:
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
                if stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    raw = stream.read(cm.MAX_DOCUMENT + 1)
                    if len(raw) <= cm.MAX_DOCUMENT:
                        for line in raw.decode("utf-8", errors="replace").splitlines():
                            if line.startswith("["):
                                break
                            if line.startswith(prefix):
                                candidate = line[len(prefix):].strip()
                                if len(candidate) <= 128 and not any(unicodedata.category(c).startswith("C") for c in candidate):
                                    name = candidate
                                break
        except OSError:
            pass
        result.append({"vmid":vmid, "node":node, "type":kind, "name":name})
    return result


def same_identity(a, b):
    return all(a[k] == b[k] for k in IDENTITY) and a.get("guest_instance")==b.get("guest_instance")


def conflicts(a, b):
    if a["vmid"] != b["vmid"]:
        return False
    if a["type"] != b["type"]:
        return True  # PVE VMID namespace is shared.
    if (a["share_id"], a["subdir"]) == (b["share_id"], b["subdir"]):
        return True
    p, q = a["guest_path"], b["guest_path"]
    return bool(p and q and (p == q or p.startswith(q+"/") or q.startswith(p+"/")))


def validate_collection(records):
    need(isinstance(records, list) and len(records) <= cm.MAX_DEFINITIONS,
         "invalid-attachment-collection")
    seen = []
    for record in records:
        validate(record)
        need(not any(r["id"] == record["id"] or conflicts(r, record) for r in seen),
             "duplicate-or-conflicting-attachment")
        seen.append(record)
    return records


def list_definitions(directory=DIRECTORY):
    if not os.path.lexists(directory):
        # An absent catalog is supported during incremental rollout.
        return []
    need(directory.is_dir() and not directory.is_symlink()
         and directory.parent.is_dir() and not directory.parent.is_symlink(), "unsafe-attachment-catalog")
    records = []
    for path in sorted(directory.iterdir()):
        if path.name.startswith(".") or path.suffix != ".json":
            continue
        need(cm.matches(cm.ID, path.stem) and len(records) < cm.MAX_DEFINITIONS,
             "invalid-attachment-filename")
        record = validate(cm.read_json(path))
        need(record["id"] == path.stem, "attachment-filename-mismatch")
        records.append(record)
    return validate_collection(records)


def fingerprint(records):
    return hashlib.sha256(json.dumps(sorted(records, key=lambda r:r["id"]),
                                    sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def legacy_fingerprint(directory=cm.PVE_ROOT / "share-manager" / "attachments"):
    """Hash shared legacy attachment records, without executing shell syntax."""
    if not os.path.lexists(directory):
        return fingerprint([])
    need(directory.is_dir() and not directory.is_symlink(), "unsafe-legacy-attachment-directory")
    records = []
    for path in sorted(directory.iterdir()):
        if path.name.startswith(".") or path.suffix != ".conf":
            continue
        need(cm.matches(cm.ID, path.stem) and len(records) < cm.MAX_DEFINITIONS,
             "invalid-legacy-attachment-filename")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            st = os.fstat(stream.fileno())
            need(stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid()
                 and not st.st_mode & 0o022, "unsafe-legacy-attachment-record")
            raw = stream.read(cm.MAX_DOCUMENT + 1)
            need(len(raw) <= cm.MAX_DOCUMENT, "legacy-attachment-too-large")
            records.append({"id": path.stem, "digest": hashlib.sha256(raw).hexdigest()})
    return fingerprint(records)


def validate_legacy_identity(candidate, observation, node, mode):
    need(observation["ok"] is True and observation["read_only"] is True
         and observation["mode"] == mode and observation["node"] == node
         and observation["warning_count"] == 0, "attachment-observation-unverified")
    for view in observation["attachments"]:
        legacy = view["observed"]
        if legacy["id"] == candidate["id"]:
            need(same_identity(candidate, legacy), "attachment-identity-conflict")
        else:
            need(not conflicts(candidate, legacy), "legacy-attachment-conflict")


def guest_owners(path=None):
    value = cm.read_json(cm.PVE_ROOT / ".vmlist" if path is None else path, cm.MAX_INVENTORY)
    need(isinstance(value, dict) and isinstance(value.get("ids"), dict)
         and len(value["ids"]) <= 16384, "guest-roster-unavailable")
    result = {}
    for vmid, row in value["ids"].items():
        need(cm.matches(VMID, vmid) and isinstance(row, dict)
             and cm.matches(cm.NODE, row.get("node")) and row.get("type") in ("qemu", "lxc"),
             "invalid-guest-roster")
        result[vmid] = (row["node"], "vm" if row["type"] == "qemu" else "lxc")
    return result


def owner(record, owners):
    item = owners.get(record["vmid"])
    if not item or item[1] != record["type"] or not cm.matches(gi.INSTANCE,record.get("guest_instance")):
        return None
    return item[0] if gi.lookup(item[0],item[1],record["vmid"]) == record["guest_instance"] else None


def compare(records, shares, observation, owners, eligible):
    """Separate desired state and current owner from legacy runtime observations."""
    validate_collection(records)
    by_share = {s["id"]:s for s in shares}
    observed = {a["id"]: a["observed"] for a in observation["attachments"]}
    desired_ids = {a["id"] for a in records}
    rows = []
    for record in records:
        sid = record["share_id"]
        current = owner(record, owners)
        legacy = observed.get(record["id"])
        share = by_share.get(sid)
        required = record["desired_attached"]
        findings = []
        assignment = "unknown"
        if not share:
            findings.append("share-definition-missing")
        elif current:
            if share["distribution"] == "selected-nodes" and current not in share["nodes"]:
                assignment = "not-selected"
                if required:
                    findings.append("required-share-not-assigned")
            elif eligible is not None:
                assignment = "assigned" if cm.effective_policy(share, current, eligible) is not None else "ineligible"
                if assignment == "ineligible" and required:
                    findings.append("required-share-not-assigned")
            else:
                assignment = "eligibility-unknown"
        if current is not None and not allowed_on(record, current):
            assignment = "not-allowed"
            findings.append("guest-owner-not-allowed")
        if current is None:
            findings.append("guest-instance-unbound-or-mismatch")
        if legacy is None:
            # Absence of an observed execution record is not proof of no guest mapping.
            registration = "not-observed"
            findings.append("attachment-registration-not-observed")
        elif not same_identity(record, legacy):
            registration = "conflict"
            findings.append("attachment-identity-conflict")
        else:
            registration = "present"
            if current is None or legacy["owner_node"] != current:
                findings.append("attachment-owner-observation-mismatch")
            elif current == observation["node"] and legacy["ownership"] == "local":
                if legacy["configured"] is None or legacy["slot_conflict"] is not False or legacy["mapping_matches"] is False:
                    findings.append("attachment-config-not-verified")
                elif legacy["configured"] != legacy["recorded_attached"]:
                    findings.append("attachment-bookkeeping-drift")
                elif legacy["configured"] != record["desired_attached"]:
                    findings.append("attachment-state-drift")
                if legacy["service_enabled"] is None:
                    findings.append("attachment-startup-unknown")
                elif legacy["service_enabled"] != record["startup_enabled"]:
                    findings.append("attachment-startup-drift")
        rows.append({"id":record["id"], "desired":record, "owner_node":current,
                     "required_share_node":current if required else None,
                     "share_assignment":assignment, "registration":registration,
                     "migration_readiness":"not-validated", "findings":findings})
    return {"schema_version":1, "fingerprint":fingerprint(records), "definitions":rows,
            "unmanaged_observed_ids":sorted(set(observed)-desired_ids)}


def preview_import(observation, shares, records):
    need(observation["ok"] is True and observation["read_only"] is True
         and observation["mode"] == "standalone" and observation["warning_count"] == 0,
         "attachment-import-observation-unverified")
    by_share = {s["id"] for s in shares}
    known = {r["id"]:r for r in records}
    candidates, skipped = [], []
    for view in observation["attachments"]:
        a = view["observed"]
        sid = a["id"]
        if sid in known:
            skipped.append({"id":sid,"reason":"already-defined" if same_identity(known[sid],a) else "identity-conflict"})
            continue
        try:
            need(a["ownership"] == "local" and a["owner_node"] == observation["node"]
                 and a["share_id"] in by_share and type(a["configured"]) is bool
                 and a["configured"] == a["recorded_attached"] and a["slot_conflict"] is False
                 and (not a["configured"] or a["type"] == "lxc" or a["mapping_matches"] is True)
                 and type(a["service_enabled"]) is bool, "attachment-observation-unverified")
            record = {k:a[k] for k in IDENTITY}
            instance=gi.current(observation["node"],a["type"],a["vmid"])
            need(a.get("guest_instance")==instance,"legacy-instance-not-adopted")
            record.update(schema_version=1, revision=1, guest_instance=instance, desired_attached=a["configured"],
                          startup_enabled=a["service_enabled"])
            validate_collection(records+candidates+[record])
            candidates.append(record)
        except (cm.ConfigError,OSError,ValueError):
            skipped.append({"id":sid,"reason":"attachment-needs-review"})
    return {"preview":True,"attachments":candidates,"skipped":skipped}


def proposed(records, candidate, expected, shares):
    validate_collection(records)
    validate(candidate)
    need(type(expected) is int and 0 <= expected < 2**53 - 1
         and candidate["revision"] == expected+1, "attachment-revision-conflict")
    old = next((r for r in records if r["id"] == candidate["id"]), None)
    need((old is None and expected == 0) or (old is not None and old["revision"] == expected),
         "attachment-revision-conflict")
    if old is None or (candidate["desired_attached"] and not old["desired_attached"]) or (candidate["startup_enabled"] and not old["startup_enabled"]):
        need(secure_guest_path(candidate["guest_path"],candidate["type"]),"guest-path-must-be-under-mnt")
    need(cm.matches(gi.INSTANCE,candidate.get("guest_instance")) and (old is None or (same_identity(old, candidate) and old.get("guest_instance")==candidate.get("guest_instance"))), "attachment-identity-immutable")
    need(any(s["id"] == candidate["share_id"] for s in shares), "share-definition-missing")
    return validate_collection([r for r in records if r["id"] != candidate["id"]]+[candidate])


def publish(directory, candidate, expected, shares, recheck):
    proposed(list_definitions(directory), candidate, expected, shares)
    recheck()
    parent = directory.parent
    need(parent.is_dir() and not parent.is_symlink(), "unsafe-attachment-catalog-parent")
    directory.mkdir(exist_ok=True)
    need(directory.is_dir() and not directory.is_symlink(), "unsafe-attachment-catalog")
    path = directory / (candidate["id"]+".json")
    data = (json.dumps(candidate, sort_keys=True, separators=(",", ":"))+"\n").encode()
    fd, name = tempfile.mkstemp(prefix=".attachment-", dir=directory)
    temp = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        recheck()
        os.replace(temp, path)
        need(cm.read_json(path) == candidate, "attachment-publication-unverified")
    finally:
        temp.unlink(missing_ok=True)
    return candidate


def apply(candidate, expected):
    import watcher
    need(os.geteuid() == 0, "attachment-publication-requires-root")
    validate(candidate)
    node = cm.check_standalone()
    # Serialize with share catalog, legacy registration and guest attachment operations.
    from contextlib import ExitStack
    with ExitStack() as stack:
        for lock in (cm.LOCK_FILE, cm.LOCK_DIRECTORY/"registration.lock", cm.LOCK_DIRECTORY/"attachments.lock"):
            stack.enter_context(cm.local_writer_lock(lock))
        def recheck():
            need(cm.check_standalone() == node and owner(candidate, guest_owners()) == node,
                 "guest-owner-not-local")
        recheck()
        shares = cm.list_definitions(cm.DEFAULT_DIRECTORY)
        previous = next((r for r in list_definitions() if r["id"] == candidate["id"]), None)
        if previous is None or previous.get("allowed_nodes") != candidate.get("allowed_nodes"):
            check_placement(candidate, next((s for s in shares if s["id"] == candidate["share_id"]), None), node, {node})
        observation = watcher.observe()
        validate_legacy_identity(candidate, observation, node, "standalone")
        return publish(DIRECTORY, candidate, expected, shares, recheck)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list")
    sub.add_parser("preview-import")
    v = sub.add_parser("validate")
    v.add_argument("file", type=Path)
    p = sub.add_parser("apply")
    p.add_argument("file", type=Path)
    p.add_argument("--expected-revision", type=int, required=True)
    args = parser.parse_args()
    try:
        if args.command == "list":
            result = {"attachments":list_definitions()}
        elif args.command == "validate":
            result = {"attachment":validate(cm.read_json(args.file))}
        elif args.command == "apply":
            result = {"published":True,"attachment":apply(cm.read_json(args.file),args.expected_revision)}
        else:
            import watcher
            result = preview_import(watcher.observe(), cm.list_definitions(cm.DEFAULT_DIRECTORY), list_definitions())
        print(json.dumps({"ok":True,"schema_version":1,**result}))
        return 0
    except (cm.ConfigError, OSError, ValueError, KeyError, TypeError):
        print(json.dumps({"ok":False,"error":"attachment-operation-blocked-or-unverified"}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
