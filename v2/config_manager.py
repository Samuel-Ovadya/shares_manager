#!/usr/bin/env python3
"""Global share configuration contract for Share Manager.

Read-only validation/import plus root-only standalone configuration publication.
No credentials, runtime mutations, queue submission or runtime reconciliation.
"""
import argparse
import fcntl
import ipaddress
import json
import os
import posixpath
import re
import stat
import sys
import tempfile
import unicodedata
from pathlib import Path
from contextlib import contextmanager

PVE_ROOT = Path("/etc/pve")
DEFAULT_DIRECTORY = PVE_ROOT / "share-manager" / "shares"
LOCK_DIRECTORY = Path("/run/lock/share-manager")
LOCK_FILE = LOCK_DIRECTORY / "global-config.lock"
ALLOWED_MOUNT_ROOT = "/mnt/nas"
MAX_DOCUMENT = 64 * 1024
MAX_INVENTORY = 2 * 1024 * 1024
MAX_DEFINITIONS = 1024
ID = re.compile(r"[a-f0-9]{32}")
NAME = re.compile(r"[A-Za-z0-9._-]{1,128}")
NODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}")
LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
POLICIES = {"manual", "always", "on-demand"}
DISTRIBUTIONS = {"all-eligible-nodes", "selected-nodes"}
MODE_FIELDS = {"file_mode", "dir_mode"}
MODE = re.compile(r"0[0-7]{3}")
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
    require(isinstance(record, dict) and set(record) in (FIELDS, FIELDS | MODE_FIELDS),
            "Share fields must exactly match schema version 1")
    require(type(record["schema_version"]) is int and record["schema_version"] == 1,
            "Unsupported share schema")
    require(type(record["revision"]) is int and 1 <= record["revision"] <= 2**53 - 1,
            "Invalid revision")
    require(matches(ID, record["id"]), "Invalid global share ID")
    require(matches(NAME, record["name"]) and record["name"] not in {".", ".."}
            and not record["name"].startswith("--"), "Invalid share name")
    if MODE_FIELDS <= set(record):
        require(all(matches(MODE,record[k]) for k in MODE_FIELDS), "Invalid octal permission mode")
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


def mount_modes(sid, name, server, path, file_mode, dir_mode, directory=DEFAULT_DIRECTORY):
    """A managed definition takes precedence only when explicitly configured.
    Legacy records retain their local values; mismatched evidence fails closed."""
    require(all(matches(MODE,v) for v in (file_mode,dir_mode)), "Invalid local mode")
    if not matches(ID,sid):
        return file_mode,dir_mode
    require(directory.is_dir() and not directory.is_symlink(),"Share catalog unavailable")
    target=directory/(sid+".json")
    if not os.path.lexists(target):
        return file_mode,dir_mode
    record=validate_share(read_json(target))
    require((record["id"],record["name"],record["server"],record["mount_point"])==
            (sid,name,server,path),"Share definition identity mismatch")
    return record.get("file_mode",file_mode),record.get("dir_mode",dir_mode)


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


def standalone_node(members, mountinfo, corosync_present):
    """Classify only the verified standalone shape; refuse ambiguous states."""
    require(not corosync_present, "Cluster writes require a validated distributed lock")
    require(isinstance(members, dict) and set(members) == {"nodename", "version"}
            and type(members["version"]) is int and members["version"] == 0
            and matches(NODE, members["nodename"]),
            "Cannot confirm standalone pmxcfs; refusing write")
    entries = []
    for line in mountinfo.splitlines():
        fields = line.split(" - ", 1)
        if len(fields) == 2:
            left, right = fields[0].split(), fields[1].split()
            if len(left) >= 6 and left[4] == "/etc/pve":
                entries.append((left, right))
    require(len(entries) == 1, "Cannot confirm mounted pmxcfs; refusing write")
    left, right = entries[0]
    require(len(right) >= 3 and right[:2] == ["fuse", "/dev/fuse"]
            and left[3] == "/" and "rw" in left[5].split(",")
            and "rw" in right[2].split(","),
            "pmxcfs is not confirmed writable; refusing write")
    return members["nodename"]


def check_standalone():
    try:
        members = read_json(PVE_ROOT / ".members")
        with open("/proc/self/mountinfo", encoding="utf-8") as stream:
            mountinfo = stream.read(MAX_INVENTORY + 1)
        require(len(mountinfo) <= MAX_INVENTORY, "Mount observation exceeds limit")
        # Check both known Corosync config paths; a dangling symlink counts
        # as ambiguous too. No fallback to standalone if either is present.
        def present(path):
            try:
                path.lstat()
                return True
            except FileNotFoundError:
                return False
        corosync_present = (present(PVE_ROOT / "corosync.conf") or
                            present(Path("/etc/corosync/corosync.conf")))
    except OSError as exc:
        raise ConfigError("Cannot verify standalone deployment") from exc
    return standalone_node(members, mountinfo, corosync_present)


@contextmanager
def local_writer_lock(path):
    """Serialize cooperating standalone writers; never a distributed lock."""
    fd = None
    try:
        path.parent.mkdir(mode=0o700, exist_ok=True)
        st = path.parent.lstat()
        require(stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid()
                and not (st.st_mode & 0o022), "Unsafe local lock directory")
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        st = os.fstat(fd)
        require(stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid()
                and not (st.st_mode & 0o077), "Unsafe local lock file")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ConfigError("Configuration writer is busy; retry after inspection") from exc
        yield
    except OSError as exc:
        raise ConfigError("Local configuration lock unavailable") from exc
    finally:
        if fd is not None:
            os.close(fd)


def proposed_catalog(records, candidate, expected_revision, node, *, eligible_nodes=None, edit_decommissioned=False, deassign_local_node=False):
    """Validate one CAS publication with no runtime side effects."""
    validate_collection(records)
    validate_share(candidate)
    require(type(expected_revision) is int and 0 <= expected_revision < 2**53 - 1,
            "Invalid expected revision")
    require(candidate["revision"] == expected_revision + 1,
            "Candidate revision must increment expected revision by one")
    require(candidate["mount_point"].startswith(ALLOWED_MOUNT_ROOT + "/"),
            "Mount path outside initial authorized root /mnt/nas")
    # Only callers holding the relevant writer lock may supply a verified roster.
    if eligible_nodes is None:
        require(matches(NODE, node) and set(candidate["nodes"]) <= {node},
                "Standalone assignments must refer to the local node")
    else:
        require(isinstance(eligible_nodes, (set, frozenset)) and
                1 <= len(eligible_nodes) <= 256 and
                all(matches(NODE, n) for n in eligible_nodes) and
                node in eligible_nodes and set(candidate["nodes"]) <= eligible_nodes,
                "Assignments must refer to verified cluster members")
    old = next((item for item in records if item["id"] == candidate["id"]), None)
    require((old is None and expected_revision == 0) or
            (old is not None and old["revision"] == expected_revision),
            "Revision conflict; reload configuration")
    if old is not None:
        immutable = ("id", "protocol", "credential_ref") if edit_decommissioned else ("id", "protocol", "server", "name", "mount_point", "credential_ref")
        require(not edit_decommissioned or eligible_nodes is None, "Identity edit requires standalone verified absence")
        require(all(old[key] == candidate[key] for key in immutable),
                "Identity, location and credential reference changes require a dedicated workflow")
        if deassign_local_node:
            require(eligible_nodes is not None and old["distribution"] == candidate["distribution"] == "selected-nodes"
                    and node in old["nodes"] and len(old["nodes"])>1
                    and candidate["nodes"]=={n:p for n,p in old["nodes"].items() if n!=node}
                    and candidate["default_mount_policy"]==old["default_mount_policy"]
                    and not edit_decommissioned,"Invalid local deassignment")
        else:
            require(not (old["distribution"] == "all-eligible-nodes" and
                         candidate["distribution"] == "selected-nodes")
                    and (candidate["distribution"] == "all-eligible-nodes"
                         or set(old["nodes"]) <= set(candidate["nodes"])),
                    "Node assignment removal requires a dedicated workflow")
    return validate_collection([item for item in records if item["id"] != candidate["id"]] + [candidate])


def publish_definition(directory, candidate, expected_revision, node, recheck, *, eligible_nodes=None, edit_decommissioned=False, deassign_local_node=False):
    """Publish under the caller's exclusive writer lock; roster is verified externally."""
    temp = None
    try:
        # Never follow a symlink for the application configuration directories.
        parent = directory.parent
        if os.path.lexists(parent):
            require(parent.is_dir() and not parent.is_symlink(), "Unsafe configuration parent")
        exists = os.path.lexists(directory)
        records = list_definitions(directory) if exists else []
        proposed_catalog(records, candidate, expected_revision, node, eligible_nodes=eligible_nodes, edit_decommissioned=edit_decommissioned, deassign_local_node=deassign_local_node)
        require(recheck() == node, "Deployment changed; refusing write")
        if not exists:
            parent.mkdir(exist_ok=True)
            require(parent.is_dir() and not parent.is_symlink(), "Unsafe configuration parent")
            directory.mkdir(exist_ok=True)
            require(directory.is_dir() and not directory.is_symlink(), "Unsafe configuration directory")
        target = directory / (candidate["id"] + ".json")
        payload = (json.dumps(candidate, indent=2, ensure_ascii=True) + "\n").encode()
        require(len(payload) <= MAX_DOCUMENT, "JSON document exceeds size limit")
        # Same-directory, randomized unpublished file then rename; do not
        # depend on pmxcfs O_EXCL for distributed locking or fsync durability.
        fd, name = tempfile.mkstemp(prefix=".share-manager-", dir=directory)
        temp = Path(name)
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
        require(recheck() == node, "Deployment changed; refusing write")
        os.replace(temp, target)
        temp = None
        try:
            require(read_json(target) == candidate,
                    "Publication outcome uncertain; reload catalog before retrying")
        except ConfigError as exc:
            raise ConfigError("Publication outcome uncertain; reload catalog before retrying") from exc
        return candidate
    except OSError as exc:
        raise ConfigError("Publication failed or uncertain; inspect catalog before retrying") from exc
    finally:
        if temp is not None:
            try:
                temp.unlink()
            except OSError:
                pass


def delete_definition_locked(directory, record, recheck):
    """Delete only the verified desired JSON, under the caller's writer lock."""
    validate_share(record)
    require(any(r == record for r in list_definitions(directory)), "Share definition changed")
    target = directory / (record["id"] + ".json")
    recheck()
    require(read_json(target) == record, "Share definition changed")
    target.unlink()
    require(not os.path.lexists(target), "Share deletion outcome uncertain")
    recheck()
    return record["id"]


def apply_standalone(candidate, expected_revision):
    require(os.geteuid() == 0, "Configuration publication requires root")
    node = check_standalone()
    with local_writer_lock(LOCK_FILE):
        require(check_standalone() == node, "Deployment changed; refusing write")
        return publish_definition(DEFAULT_DIRECTORY, candidate, expected_revision,
                                  node, check_standalone)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    validate = sub.add_parser("validate", help="Validate one share JSON definition")
    validate.add_argument("file", type=Path)
    listing = sub.add_parser("list", help="Read and validate published share definitions")
    listing.add_argument("--directory", type=Path, default=DEFAULT_DIRECTORY)
    sub.add_parser("preview-import", help="Read CLI list JSON from stdin and preview candidate definitions")
    apply = sub.add_parser("apply", help="Publish a single definition (root-only, verified standalone)")
    apply.add_argument("file", type=Path)
    apply.add_argument("--expected-revision", required=True, type=int)
    args = parser.parse_args(argv)
    try:
        if args.command == "validate":
            result = {"share": validate_share(read_json(args.file))}
        elif args.command == "list":
            result = {"shares": list_definitions(args.directory)}
        elif args.command == "apply":
            result = {"published": True, "share": apply_standalone(
                validate_share(read_json(args.file)), args.expected_revision)}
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
