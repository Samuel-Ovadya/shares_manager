#!/usr/bin/env python3
"""One-shot read-only Share Manager node observer. No queue or mutation support."""
import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import signal
import stat
import subprocess
import sys
import time

import config_manager as cm
import credential_guard
import attachment_manager

CLI = Path("/usr/local/sbin/pveshare")
LOCAL_RECORDS = Path("/etc/share_manager/shares")
MAX_OUTPUT = cm.MAX_INVENTORY
MAX_ROWS = 4096
TIMEOUT = 60
STATES = {"matching", "absent", "conflict", "unknown"}
IDENTITY = re.compile(r"[A-Za-z0-9._-]{1,128}")
VMID = re.compile(r"[1-9][0-9]{0,8}")


def need(condition, reason):
    cm.require(condition, reason)


def utcnow():
    return dt.datetime.now(dt.timezone.utc)


def timestamp(value):
    need(isinstance(value, str) and len(value) <= 64, "invalid-observation-timestamp")
    try:
        result = dt.datetime.fromisoformat(value)
        need(result.tzinfo is not None, "invalid-observation-timestamp")
        return result.astimezone(dt.timezone.utc)
    except (ValueError, OverflowError) as exc:
        raise cm.ConfigError("invalid-observation-timestamp") from exc


def safe_id(value):
    return cm.matches(IDENTITY, value) and value not in (".", "..") and not value.startswith("--")


def nullable_bool(value):
    return value is None or type(value) is bool


def safe_text(value, limit=256):
    return (isinstance(value, str) and len(value) <= limit
            and all(ord(c) >= 32 and ord(c) != 127 for c in value))


def public_share(row):
    fields = ("id", "name", "dsm_ip", "mount_point", "mount_state", "mounted",
              "nas_reachable", "service_enabled", "unit_file_state", "service_active")
    need(isinstance(row, dict) and all(key in row for key in fields), "invalid-share-observation")
    need(safe_id(row["id"]) and safe_id(row["name"]) and cm.valid_server(row["dsm_ip"])
         and cm.valid_path(row["mount_point"]), "invalid-share-identity")
    need(isinstance(row["mount_state"], str) and row["mount_state"] in STATES,
         "invalid-share-mount-state")
    need(all(nullable_bool(row[k]) for k in ("mounted", "nas_reachable", "service_enabled")),
         "invalid-share-boolean")
    expected_mounted = None if row["mount_state"] == "unknown" else row["mount_state"] == "matching"
    need(row["mounted"] is expected_mounted, "contradictory-share-mount-state")
    need(all(row[k] is None or safe_text(row[k], 64) for k in ("unit_file_state", "service_active")),
         "invalid-service-observation")
    # Do not forward undocumented fields or diagnostic text.
    return {key: row[key] for key in fields}


def public_attachment(row, node):
    fields = ("id", "share_id", "type", "vmid", "owner_node", "ownership", "subdir",
              "guest_path", "recorded_attached", "configured", "mapping_matches",
              "slot_conflict", "attached", "runtime", "observed_guest_paths",
              "service_enabled", "unit_file_state", "service_active")
    need(isinstance(row, dict) and all(key in row for key in fields), "invalid-attachment-observation")
    need(safe_id(row["id"]) and safe_id(row["share_id"]) and cm.matches(VMID, row["vmid"])
         and row["type"] in ("lxc", "vm"), "invalid-attachment-identity")
    owner = row["owner_node"]
    need(owner is None or cm.matches(cm.NODE, owner), "invalid-owner")
    relation = "unknown" if owner is None else "local" if owner == node else "remote"
    need(row["ownership"] == relation, "inconsistent-owner")
    need(type(row["recorded_attached"]) is bool and all(nullable_bool(row[k]) for k in
         ("configured", "mapping_matches", "slot_conflict", "attached", "service_enabled")),
         "invalid-attachment-boolean")
    need(isinstance(row["runtime"], str) and row["runtime"] in STATES, "invalid-attachment-runtime")
    need(safe_text(row["subdir"], 4096) and safe_text(row["guest_path"], 4096),
         "invalid-attachment-path")
    paths = row["observed_guest_paths"]
    need(paths is None or (isinstance(paths, list) and len(paths) <= MAX_ROWS
         and all(safe_text(p, 4096) and p.startswith("/") for p in paths)), "invalid-guest-paths")
    need(all(row[k] is None or safe_text(row[k], 64) for k in ("unit_file_state", "service_active")),
         "invalid-attachment-service")
    if relation != "local":
        need(row["runtime"] == "unknown" and all(row[k] is None for k in
             ("configured", "mapping_matches", "slot_conflict", "attached", "observed_guest_paths",
              "service_enabled", "unit_file_state", "service_active")), "nonlocal-observation")
    pending=row.get("pending")
    need(nullable_bool(pending) and (pending is not True or
         (row["type"]=="vm" and row["configured"] is True
          and row["recorded_attached"] is True and relation=="local")), "invalid-pending-attachment")
    instance=row.get("guest_instance")
    need(instance is None or cm.matches(attachment_manager.gi.INSTANCE,instance),"invalid-guest-instance")
    tag=row.get("dirid")
    need(tag is None or (isinstance(tag,str) and (tag=="" or
         re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}",tag))),"invalid-attachment-tag")
    return {**{key: row[key] for key in fields}, **({"pending":pending} if "pending" in row else {}), **({"dirid":tag} if "dirid" in row else {}), "guest_instance":instance}


def validate_inventory(data, node, now):
    need(isinstance(data, dict) and data.get("ok") is True and type(data.get("exit_code")) is int
         and data["exit_code"] == 0 and type(data.get("schema_version")) is int
         and data["schema_version"] == 1 and data.get("node") == node, "invalid-inventory-envelope")
    when = timestamp(data.get("observed_at"))
    age = (now - when).total_seconds()
    need(-5 <= age <= 90, "stale-or-future-inventory")
    errors = data.get("errors")
    need(isinstance(errors, list) and len(errors) <= MAX_ROWS
         and all(isinstance(e, str) and len(e) <= 4096 for e in errors), "invalid-inventory-errors")
    result = {}
    for collection, validate in (("shares", public_share),
                                 ("attachments", lambda r: public_attachment(r, node))):
        rows = data.get(collection)
        need(isinstance(rows, list) and len(rows) <= MAX_ROWS, "invalid-inventory-collection")
        items = {}
        for row in rows:
            item = validate(row)
            need(item["id"] not in items, "duplicate-observed-id")
            items[item["id"]] = item
        result[collection] = items
    result["observed_at"] = when.isoformat()
    result["warning_count"] = len(errors)
    return result


def fingerprint(records):
    payload = json.dumps(sorted(records, key=lambda r: r["id"]), sort_keys=True,
                         separators=(",", ":"), ensure_ascii=True).encode()
    return hashlib.sha256(payload).hexdigest()


def assignment(record, node, eligible):
    if record["distribution"] == "selected-nodes" and node not in record["nodes"]:
        return "unassigned", None
    if eligible is None:
        return "unknown", None
    policy = cm.effective_policy(record, node, eligible)
    return ("assigned", policy) if policy else ("ineligible", None)


def same_identity(record, observed):
    return (record["name"], record["server"], record["mount_point"]) == (
        observed["name"], observed["dsm_ip"], observed["mount_point"])


def collision(record, other):
    p, q = record["mount_point"], other["mount_point"]
    return (p == q or p.startswith(q + "/") or q.startswith(p + "/")
            or cm.endpoint_key(record) == cm.endpoint_key(
                {"server": other["dsm_ip"], "name": other["name"]}))


def compare(records, inventory, node, eligible, complete, now, mode="standalone",
            connectivity=False, vm_probe=False):
    """Pure comparison; no subprocesses, files, or mutation plans."""
    cm.validate_collection(records)
    need(cm.matches(cm.NODE, node), "invalid-node")
    obs = validate_inventory(inventory, node, now)
    local, desired = obs["shares"], {r["id"]: r for r in records}
    complete = bool(complete and not obs["warning_count"])
    shares = []
    assignment_by_id = {}
    for sid in sorted(set(local) | set(desired)):
        d, actual = desired.get(sid), local.get(sid)
        findings = []
        assigned, policy = assignment(d, node, eligible) if d else ("unmanaged", None)
        assignment_by_id[sid] = assigned
        registration = "present" if actual else "absent" if complete else "unknown"
        identity = None if not d or not actual else same_identity(d, actual)
        if not d:
            findings.append("unmanaged-local-share")
        elif assigned in ("unassigned", "ineligible"):
            if actual:
                findings.append("unexpected-local-registration")
        elif assigned == "unknown":
            findings.append("unknown-assignment")
        elif not actual:
            if any(collision(d, o) for o in local.values()):
                findings.append("identity-conflict")
            else:
                findings.append("missing-registration" if complete else "unknown-registration")
        elif not identity:
            findings.append("identity-conflict")
        else:
            if any(collision(d, o) for oid, o in local.items() if oid != sid):
                findings.append("identity-conflict")
            mount = actual["mount_state"]
            enabled = actual["service_enabled"]
            if mount == "conflict":
                findings.append("mount-conflict")
            elif mount == "unknown":
                findings.append("unknown-mount")
            elif policy == "always" and mount == "absent":
                findings.append("mount-drift")
            if enabled is None:
                findings.append("unknown-startup-policy")
            elif enabled != (policy == "always"):
                findings.append("startup-policy-drift")
        if actual:
            if actual["nas_reachable"] is False:
                findings.append("nas-unreachable")
            if actual["service_active"] == "failed":
                findings.append("service-failed")
        # Credential readiness is not inferable from reference, mount or reachability.
        shares.append({"id": sid, "assignment": assigned, "mount_policy": policy,
                       "desired_revision": d["revision"] if d else None,
                       "desired": {k: d[k] for k in ("name", "server", "mount_point")} if d else None,
                       "registration": registration, "identity_matches": identity,
                       "credential_readiness": "unknown", "migration_readiness": "not-validated",
                       "observed": actual, "findings": findings})
    share_views = {item["id"]: item for item in shares}
    attachments = []
    for aid, actual in sorted(obs["attachments"].items()):
        findings = []
        if actual["ownership"] == "unknown":
            findings.append("unknown-owner")
        elif actual["ownership"] == "local":
            if actual["slot_conflict"] is True or actual["mapping_matches"] is False:
                findings.append("attachment-conflict")
            if actual["configured"] is not None and actual["configured"] != actual["recorded_attached"]:
                findings.append("attachment-bookkeeping-mismatch")
            if actual["configured"] is None:
                findings.append("unknown-attachment-config")
            if actual["runtime"] == "conflict":
                findings.append("guest-mount-conflict")
            elif actual["runtime"] == "absent" and actual["configured"] is True:
                findings.append("guest-mount-absent")
            elif actual["runtime"] == "unknown":
                findings.append("unknown-guest-runtime")
            if actual["configured"] is True or actual["runtime"] == "matching":
                sid = actual["share_id"]
                if sid not in desired or assignment_by_id.get(sid) in ("unassigned", "ineligible"):
                    findings.append("dependency-inconsistency")
                else:
                    view = share_views[sid]
                    host = view["observed"]
                    if (view["assignment"] != "assigned" or view["identity_matches"] is not True
                            or host is None or host["mount_state"] != "matching"
                            or "identity-conflict" in view["findings"]):
                        findings.append("dependency-not-verified")
        attachments.append({"id": aid, "observed": actual, "findings": findings})
    return {"ok": True, "schema_version": 1, "node": node, "mode": mode,
            "read_only": True, "watcher_version": 1, "cli_version": None,
            "cli_schema_version": 1, "catalog_fingerprint": fingerprint(records),
            "observed_at": obs["observed_at"], "generated_at": now.isoformat(),
            "inventory_complete_for_absence": complete, "warning_count": obs["warning_count"],
            "probes": {"connectivity_requested": connectivity, "vm_requested": vm_probe},
            "shares": shares, "attachments": attachments}


def dependency_readiness(records, observation, eligible):
    """Advisory placement and mount evidence; never a guest-start or mutation gate."""
    local = observation["node"]
    desired = {r["id"]: r for r in records}
    views = {r["id"]: r for r in observation["shares"]}
    dependencies = {(sid, local): {} for sid in views}

    def add(sid, node, aid, source):
        dependencies.setdefault((sid, node), {}).setdefault(aid, set()).add(source)

    # Desired attachments follow the observed guest owner, not the registering node.
    for row in observation["attachment_catalog"]["definitions"]:
        record = row["desired"]
        if record["desired_attached"]:
            add(record["share_id"], row["owner_node"], record["id"], "desired-attached")
    # A persistent configured device or matching runtime also requires the filesystem,
    # regardless of whether a desired catalog record or startup policy exists.
    for row in observation["attachments"]:
        actual = row["observed"]
        if actual["ownership"] == "local":
            if actual["configured"] is True:
                add(actual["share_id"], local, actual["id"], "observed-configured")
            if actual["runtime"] == "matching":
                add(actual["share_id"], local, actual["id"], "observed-runtime")
    rows = []
    for (sid, node), required in sorted(dependencies.items(),
                                         key=lambda item: (item[0][0], item[0][1] or "")):
        record = desired.get(sid)
        view = views.get(sid) if node == local else None
        assigned, policy = ("unknown", None) if node is None else (
            assignment(record, node, eligible) if record else ("unmanaged", None))
        findings = []
        if required:
            if node is None:
                findings.append("required-owner-unknown")
            elif eligible is None:
                findings.append("required-owner-membership-unverified")
            elif node not in eligible:
                findings.append("required-owner-not-member")
            if not record:
                findings.append("required-share-definition-missing")
            elif assigned in ("unassigned", "ineligible"):
                findings.append("required-share-not-assigned")
        actual = view["observed"] if view else None
        mount = "unknown"
        if view:
            if view["identity_matches"] is False or "identity-conflict" in view["findings"]:
                mount = "conflict"
            elif actual and actual["mount_state"] == "conflict":
                mount = "conflict"
            elif view["identity_matches"] is True and actual:
                mount = actual["mount_state"]
            elif view["registration"] == "absent":
                # No registration does not prove that the intended path is unmounted.
                findings.append("local-share-registration-absent")
        if required and mount != "matching":
            findings.append("required-mount-" + mount)
            if node == local and (mount in ("absent", "conflict") or
                                  (actual and actual["mount_state"] in ("absent", "conflict"))) and any(
                    {"observed-configured", "observed-runtime"} & sources
                    for sources in required.values()):
                findings.append("guest-filesystem-exposure-risk")
        rows.append({
            "share_id": sid, "node": node, "assignment": assigned,
            "mount_policy": policy,
            "startup_mount_requested": None if policy is None else policy == "always",
            "required_attachments": [
                {"id": aid, "evidence": sorted(sources)}
                for aid, sources in sorted(required.items())],
            "mount_readiness": mount,
            "credential_readiness": view["credential_readiness"] if view else "unknown",
            "migration_readiness": "not-validated", "findings": findings})
    return {"schema_version": 1, "read_only": True, "nodes": rows}


def registration_candidates(observation, node, mode):
    """Registration-only desired-state discovery; never mount or change a guest."""
    if (observation.get("ok") is not True or observation.get("read_only") is not True
            or observation.get("node") != node or observation.get("mode") != mode
            or observation.get("warning_count") != 0
            or observation.get("inventory_complete_for_absence") is not True):
        return []
    rows = observation["shares"]
    candidates = []
    for row in rows:
        if (row["assignment"] == "assigned" and row["registration"] == "absent"
                and row["findings"] == ["missing-registration"]
                and row["credential_readiness"] == "provisioned"):
            candidates.append(("share-register", row["id"], row["desired_revision"]))
    registered = {r["id"] for r in rows if r["assignment"] == "assigned"
                  and r["registration"] == "present" and r["identity_matches"] is True
                  and not any(f in ("identity-conflict", "mount-conflict") for f in r["findings"])}
    for row in observation.get("attachment_catalog", {}).get("definitions", []):
        item = row["desired"]
        if (row["owner_node"] == node and row["share_assignment"] == "assigned"
                and row["registration"] == "not-observed"
                and row["findings"] == ["attachment-registration-not-observed"]
                and item["share_id"] in registered):
            candidates.append(("attachment-register", item["id"], item["revision"]))
    return candidates


def cluster_members(members):
    """Normalize membership evidence, not remote host readiness or write permission."""
    need(isinstance(members, dict) and cm.matches(cm.NODE, members.get("nodename")),
         "cannot-verify-node")
    node = members["nodename"]
    cluster = members.get("cluster")
    roster = members.get("nodelist")
    need(isinstance(cluster, dict) and isinstance(roster, dict)
         and 0 < len(roster) <= 256 and node in roster
         and type(cluster.get("nodes")) is int and cluster["nodes"] == len(roster)
         and type(cluster.get("quorate")) is int and cluster["quorate"] in (0, 1),
         "cluster-membership-unverified")
    ids = set()
    nodes = {}
    for name, row in roster.items():
        need(cm.matches(cm.NODE, name) and isinstance(row, dict)
             and type(row.get("id")) is int and row["id"] > 0
             and row["id"] not in ids and type(row.get("online")) is int
             and row["online"] in (0, 1), "cluster-membership-unverified")
        ids.add(row["id"])
        nodes[name] = bool(row["online"])
    quorate = bool(cluster["quorate"])
    # Without quorum, do not derive an authoritative eligible set from stale evidence.
    need(not quorate or nodes[node], "cluster-membership-unverified")
    return {"quorate": quorate, "nodes": nodes}


def deployment():
    # Do not use a failed clustered check as standalone evidence.
    members = cm.read_json(cm.PVE_ROOT / ".members")
    need(isinstance(members, dict) and cm.matches(cm.NODE, members.get("nodename")),
         "cannot-verify-node")
    with open("/proc/self/mountinfo", encoding="utf-8") as f:
        mountinfo = f.read(MAX_OUTPUT + 1)
    need(len(mountinfo) <= MAX_OUTPUT, "mountinfo-too-large")
    entries = [line.split(" - ", 1) for line in mountinfo.splitlines() if " - " in line]
    entries = [(l.split(), r.split()) for l, r in entries
               if len(l.split()) >= 6 and l.split()[4] == "/etc/pve"]
    need(len(entries) == 1 and entries[0][0][3] == "/"
         and entries[0][1][:2] == ["fuse", "/dev/fuse"], "pmxcfs-unverified")
    if os.path.lexists(cm.PVE_ROOT / "corosync.conf") or os.path.lexists("/etc/corosync/corosync.conf"):
        try:
            evidence = cluster_members(members)
        except cm.ConfigError:
            return members["nodename"], "clustered-or-ambiguous", None, None
        # Offline members remain configured members, never proven ready.
        eligible = set(evidence["nodes"]) if evidence["quorate"] else None
        return members["nodename"], "clustered", eligible, evidence
    node = cm.standalone_node(members, mountinfo, False)
    return node, "standalone", {node}, None


def registration_manifest():
    """Only filenames/stat metadata, never open local credential-bearing records."""
    try:
        if LOCAL_RECORDS.is_symlink() or not LOCAL_RECORDS.is_dir():
            return None
        result = {}
        for p in LOCAL_RECORDS.iterdir():
            if p.name.endswith(".conf") and not p.name.startswith("."):
                st = p.lstat()
                if not stat.S_ISREG(st.st_mode) or not safe_id(p.stem) or len(result) >= MAX_ROWS:
                    return None
                result[p.stem] = (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        return result
    except OSError:
        return None


def trusted_cli():
    # The operator installs the verified CLI at this fixed symlink/path.
    resolved = CLI.resolve(strict=True)
    for p in (CLI.parent, *resolved.parents, resolved):
        st = p.stat()
        need(st.st_uid == 0 and not st.st_mode & 0o022, "unsafe-cli-path")
    st = resolved.stat()
    need(stat.S_ISREG(st.st_mode) and bool(st.st_mode & 0o111), "invalid-cli-executable")
    return resolved


def run_inventory(executable, connectivity=False, vm_probe=False, timeout=TIMEOUT):
    args = [str(executable), "--json", "status"]
    if connectivity:
        args.append("--check-connectivity")
    if vm_probe:
        args.append("--probe-vms")
    # Fixed argv, sanitized environment; no external commands supplied by UI.
    env = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
           "LANG": "C.UTF-8", "HOME": "/root"}
    process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, start_new_session=True, env=env)
    data = bytearray()
    deadline = time.monotonic() + timeout
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while True:
                remaining = deadline - time.monotonic()
                need(remaining > 0 and selector.select(remaining), "inventory-timeout")
                block = os.read(process.stdout.fileno(), 65536)
                if not block:
                    break
                data.extend(block)
                need(len(data) <= MAX_OUTPUT, "inventory-output-too-large")
        remaining = deadline - time.monotonic()
        need(remaining > 0, "inventory-timeout")
        need(process.wait(timeout=remaining) == 0, "inventory-command-failed")
        return cm.strict_json(bytes(data), MAX_OUTPUT)
    except subprocess.TimeoutExpired as exc:
        raise cm.ConfigError("inventory-timeout") from exc
    finally:
        # Also terminate lingering descendants in this dedicated process group.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.stdout.close()
        process.wait()


def observe(connectivity=False, vm_probe=False, *, inventory_timeout=TIMEOUT):
    need(os.geteuid() == 0, "observer-requires-root")
    node, mode, eligible, membership = deployment()
    first = cm.list_definitions(cm.DEFAULT_DIRECTORY)
    desired_attachments = attachment_manager.list_definitions()
    owners = attachment_manager.guest_owners() if desired_attachments else {}
    before = registration_manifest()
    raw = run_inventory(trusted_cli(), connectivity, vm_probe, timeout=inventory_timeout)
    after = registration_manifest()
    second = cm.list_definitions(cm.DEFAULT_DIRECTORY)
    need(fingerprint(first) == fingerprint(second), "catalog-changed-during-poll")
    need(attachment_manager.fingerprint(desired_attachments) ==
         attachment_manager.fingerprint(attachment_manager.list_definitions()),
         "attachment-catalog-changed-during-poll")
    if desired_attachments:
        need(owners == attachment_manager.guest_owners(), "guest-owner-changed-during-poll")
    need(deployment() == (node, mode, eligible, membership), "deployment-changed-during-poll")
    # Require a consistent, complete filename/ID manifest for negative evidence.
    observed_ids = validate_inventory(raw, node, utcnow())["shares"].keys()
    complete = before is not None and before == after and set(before) == set(observed_ids)
    result = compare(first, raw, node, eligible, complete, utcnow(), mode, connectivity, vm_probe)
    # Keep the pure comparison independent of filesystem access. Credentials
    # are local provision evidence only, never proof of current authentication.
    if eligible is not None:
        desired = {r["id"]: r for r in first}
        for row in result["shares"]:
            if row["assignment"] == "assigned":
                row["credential_readiness"] = credential_guard.readiness(desired[row["id"]], node)
    result["membership"] = membership
    result["attachment_catalog"] = attachment_manager.compare(
        desired_attachments, first, result, owners, eligible)
    result["share_dependencies"] = dependency_readiness(first, result, eligible)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-connectivity", action="store_true")
    parser.add_argument("--probe-vms", action="store_true",
                        help="Explicitly probe all locally owned VM attachment guests; trusted guests only")
    args = parser.parse_args()
    try:
        result = observe(args.check_connectivity, args.probe_vms)
        print(json.dumps(result, separators=(",", ":")))
        return 0
    except (cm.ConfigError, OSError, ValueError, OverflowError, RecursionError):
        # Do not propagate arbitrary exception text or CLI diagnostic output.
        # Only fixed, locally authored error identifiers are exposed below.
        exc = sys.exc_info()[1]
        reason = str(exc) if isinstance(exc, cm.ConfigError) else "observer-unavailable"
        print(json.dumps({"ok": False, "schema_version": 1, "read_only": True,
                          "error": reason}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
