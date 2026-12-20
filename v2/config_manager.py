#!/usr/bin/env python3
"""Read-only global share configuration contract for Share Manager.

No credentials, PVE mutations, queue submission or runtime reconciliation.
The eventual authenticated writer must enforce authorization and revision locks.
"""
import argparse
import ipaddress
import json
import os
import posixpath
import re
import stat
import sys
import unicodedata
from pathlib import Path

DEFAULT_DIRECTORY = Path("/etc/pve/share-manager/shares")
MAX_DOCUMENT = 64 * 1024
MAX_INVENTORY = 2 * 1024 * 1024
MAX_DEFINITIONS = 1024
ID = re.compile(r"[a-f0-9]{32}")
NAME = re.compile(r"[A-Za-z0-9._-]{1,128}")
NODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}")
LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
POLICIES = {"manual", "always", "on-demand"}
DISTRIBUTIONS = {"all-eligible-nodes", "selected-nodes"}
FIELDS = {
    "schema_version", "revision", "id", "name", "protocol", "server",
    "credential_ref", "mount_point", "distribution", "default_mount_policy", "nodes",
}


class ConfigError(ValueError):
    """An invalid or unavailable configuration; diagnostics exclude input values."""


def require(condition, message):
    if not condition:
        raise ConfigError(message)


def strict_json(data, limit):
    require(len(data) <= limit, "JSON document exceeds size limit")

    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, "Duplicate JSON key")
            result[key] = value
        return result

    def invalid_constant(_):
        raise ConfigError("Invalid non-finite JSON number")

    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=unique_pairs,
                          parse_constant=invalid_constant)
    except (UnicodeError, json.JSONDecodeError, RecursionError, ValueError) as exc:
        if isinstance(exc, ConfigError):
            raise
        raise ConfigError("Invalid UTF-8 JSON document") from exc


def read_json(path, limit=MAX_DOCUMENT):
    # Reject symlinks and non-regular files before opening; O_NONBLOCK prevents
    # hanging on a FIFO swapped in between lstat and open.
    try:
        require(stat.S_ISREG(path.lstat().st_mode), "Expected a regular JSON file")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            require(stat.S_ISREG(os.fstat(stream.fileno()).st_mode),
                    "Expected a regular JSON file")
            return strict_json(stream.read(limit + 1), limit)
    except OSError as exc:
        raise ConfigError("JSON file is unavailable") from exc


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def valid_server(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 253:
        return False
    # Do not allow scoped IPv6 addresses or URL/SMB path syntax.
    if "%" in value:
        return False
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return all(matches(LABEL, label) for label in value.rstrip(".").split(".")) and not value.endswith("..")


def endpoint_key(record):
    server = record["server"]
    try:
        host = str(ipaddress.ip_address(server))
    except ValueError:
        host = server.rstrip(".").lower()
    return host, record["name"].casefold()


def valid_path(value):
    return (isinstance(value, str) and 1 < len(value) <= 4096
            and value.startswith("/") and not value.startswith("//")
            and posixpath.normpath(value) == value
            and not any(unicodedata.category(c).startswith("C") or c in ",\\" for c in value))


def validate_share(record):
    require(isinstance(record, dict) and set(record) == FIELDS,
            "Share fields must exactly match schema version 1")
    require(type(record["schema_version"]) is int and record["schema_version"] == 1,
            "Unsupported share schema")
    require(type(record["revision"]) is int and 1 <= record["revision"] <= 2**53 - 1,
            "Invalid revision")
    require(matches(ID, record["id"]), "Invalid global share ID")
    require(matches(NAME, record["name"]) and record["name"] not in {".", ".."}
            and not record["name"].startswith("--"), "Invalid share name")
    require(record["protocol"] == "smb", "Unsupported protocol")
    require(valid_server(record["server"]), "Invalid NAS server")
    require(matches(ID, record["credential_ref"]), "Invalid opaque credential reference ID")
    require(valid_path(record["mount_point"]), "Invalid canonical mount path")
    require(isinstance(record["distribution"], str) and record["distribution"] in DISTRIBUTIONS,
            "Invalid distribution policy")
    require(isinstance(record["default_mount_policy"], str)
            and record["default_mount_policy"] in POLICIES, "Invalid default mount policy")
    nodes = record["nodes"]
    require(isinstance(nodes, dict) and len(nodes) <= 256, "Invalid node assignments")
    if record["distribution"] == "selected-nodes":
        require(bool(nodes), "Selected distribution requires at least one node")
    for node, policy in nodes.items():
        require(matches(NODE, node), "Invalid node name")
        require(isinstance(policy, dict) and set(policy) == {"mount_policy"},
                "Invalid node policy fields")
        require(isinstance(policy["mount_policy"], str)
                and policy["mount_policy"] in POLICIES, "Invalid node mount policy")
    return record


def effective_policy(record, node, eligible_nodes):
    validate_share(record)
    require(matches(NODE, node), "Invalid node name")
    # Eligibility comes from an external, verified node roster, not user input
    # or the presence of a configuration file. This helper does not assert readiness.
    if node not in eligible_nodes:
        return None
    assignments = record["nodes"]
    if record["distribution"] == "selected-nodes" and node not in assignments:
        return None
    return assignments.get(node, {}).get("mount_policy", record["default_mount_policy"])


def validate_collection(records):
    require(isinstance(records, list) and len(records) <= MAX_DEFINITIONS,
            "Invalid configuration collection")
    ids, endpoints, paths = set(), set(), set()
    for item in records:
        validate_share(item)
        require(item["id"] not in ids, "Duplicate global share ID")
        key = endpoint_key(item)
        require(key not in endpoints, "Duplicate SMB endpoint")
        path = item["mount_point"]
        require(path not in paths and not any(path.startswith(p + "/") or p.startswith(path + "/")
                                             for p in paths),
                "Conflicting mount paths")
        ids.add(item["id"])
        endpoints.add(key)
        paths.add(path)
    return records


def list_definitions(directory):
    require(directory.is_dir() and not directory.is_symlink(),
            "Global configuration directory is unavailable")
    records = []
    try:
        for path in sorted(directory.iterdir()):
            # Hidden temporary files and non-JSON files are not published definitions.
            if path.name.startswith(".") or path.suffix != ".json":
                continue
            require(matches(ID, path.stem), "Invalid share definition filename")
            require(len(records) < MAX_DEFINITIONS, "Too many global share definitions")
            record = validate_share(read_json(path))
            require(path.stem == record["id"], "Filename does not match global share ID")
            records.append(record)
    except OSError as exc:
        raise ConfigError("Global configuration directory is unavailable") from exc
    return validate_collection(records)


def preview_import(inventory):
    require(isinstance(inventory, dict) and inventory.get("ok") is True
            and type(inventory.get("exit_code")) is int and inventory["exit_code"] == 0
            and type(inventory.get("schema_version")) is int and inventory["schema_version"] == 1,
            "Expected a successful CLI inventory (schema version 1)")
    require(inventory.get("errors") == [], "Inventory has warnings; inspect before adoption")
    node = inventory.get("node")
    require(matches(NODE, node), "Invalid observation node")
    shares = inventory.get("shares")
    require(isinstance(shares, list) and len(shares) <= MAX_DEFINITIONS,
            "Invalid observed share collection")
    # Import only an allowlist of known identity and startup fields, never
    # forward arbitrary inventory data or infer a policy from mounted state.
    records = []
    for share in shares:
        require(isinstance(share, dict) and matches(ID, share.get("id")),
                "Legacy or invalid share ID; explicit migration required")
        enabled = share.get("service_enabled")
        require(type(enabled) is bool, "Unknown startup policy; inspect before adoption")
        records.append({
            "schema_version": 1, "revision": 1, "id": share["id"],
            "name": share.get("name"), "protocol": "smb", "server": share.get("dsm_ip"),
            "credential_ref": share["id"], "mount_point": share.get("mount_point"),
            # Existing registration is known only on this node. Expansion to
            # all eligible nodes must be explicitly approved and provisioned.
            "distribution": "selected-nodes", "default_mount_policy": "on-demand",
            "nodes": {node: {"mount_policy": "always" if enabled else "manual"}},
        })
    return validate_collection(records)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    validate = sub.add_parser("validate", help="Validate one share JSON definition")
    validate.add_argument("file", type=Path)
    listing = sub.add_parser("list", help="Read and validate published share definitions")
    listing.add_argument("--directory", type=Path, default=DEFAULT_DIRECTORY)
    sub.add_parser("preview-import", help="Read CLI list JSON from stdin and preview candidate definitions")
    args = parser.parse_args(argv)
    try:
        if args.command == "validate":
            result = {"share": validate_share(read_json(args.file))}
        elif args.command == "list":
            result = {"shares": list_definitions(args.directory)}
        else:
            result = {"preview": True, "shares": preview_import(
                strict_json(sys.stdin.buffer.read(MAX_INVENTORY + 1), MAX_INVENTORY))}
        print(json.dumps({"ok": True, "schema_version": 1, **result}, separators=(",", ":")))
        return 0
    except ConfigError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, separators=(",", ":")))
        return 1


if __name__ == "__main__":
    sys.exit(main())
