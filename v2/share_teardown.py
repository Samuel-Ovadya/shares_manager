"""Conservative standalone teardown; caller holds all infrastructure locks."""
import os
from pathlib import Path
import re
import stat
import subprocess

import config_manager as cm
import credential_guard as credentials
import startup_guard as units
import watcher

need = cm.require
ENV = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "C", "HOME": "/root"}
MAX_CONFIG = 1024 * 1024


def read_config(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(stream.fileno())
        need(stat.S_ISREG(st.st_mode) and st.st_uid == 0 and not st.st_mode & 0o022,
             "unsafe-dependency-config")
        raw = stream.read(MAX_CONFIG + 1)
        need(len(raw) <= MAX_CONFIG, "dependency-config-too-large")
        return raw.decode("utf-8")


def path_reference(text, target):
    # Conservative lexical scan, including snapshots/pending settings.
    # Recognize ordinary octal escapes and escaped spaces.
    decoded = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), text).replace("\\ ", " ")
    candidates = [str(target), *(str(p) for p in target.parents if p != Path("/"))]
    # A target prefix can represent a subdirectory; ancestors match only
    # at a path boundary, not a sibling share such as /mnt/nas/other.
    for candidate in candidates:
        suffix = r'(?=$|[\s,;:\\"\x27])' if candidate != str(target) else r'(?=$|[/\s,;:\\"\x27])'
        if re.search(re.escape(candidate) + suffix, decoded):
            return True
    return False


def dependencies_clear(record, node, observation, root=cm.PVE_ROOT):
    need(not any(a["observed"]["share_id"] == record["id"]
                 for a in observation["attachments"]), "managed-attachment-reference")
    # Desired-only definitions are dependencies too, even before execution
    # registration. The watcher read is under the same infrastructure locks.
    need(not any(a["desired"]["share_id"] == record["id"]
                 for a in observation.get("attachment_catalog", {}).get("definitions", [])),
         "desired-attachment-reference")
    paths = []
    for guest_type in ("lxc", "qemu-server"):
        directory = root / "nodes" / node / guest_type
        need(directory.is_dir() and not directory.is_symlink(), "guest-inventory-unavailable")
        paths.extend(p for p in directory.iterdir() if p.name.endswith(".conf"))
    for p in (root / "storage.cfg", root / "mapping" / "directory.cfg"):
        if os.path.lexists(p):
            paths.append(p)
    need(len(paths) <= 4096, "dependency-inventory-too-large")
    target = Path(record["mount_point"])
    for p in paths:
        need(not path_reference(read_config(p), target), "pve-path-reference")


def mount_entries():
    with open("/proc/self/mountinfo", encoding="utf-8") as f:
        raw = f.read(watcher.MAX_OUTPUT + 1)
    need(0 < len(raw) <= watcher.MAX_OUTPUT, "mountinfo-unverified")
    rows = []
    for line in raw.splitlines():
        left, sep, right = line.partition(" - ")
        fields, tail = left.split(), right.split()
        need(sep and len(fields) >= 6 and len(tail) >= 3, "mountinfo-unverified")
        decode = lambda v: re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), v)
        rows.append((Path(decode(fields[4])), fields[2], decode(fields[3]), tail[0], decode(tail[1])))
    return rows


def mount_safe(record, mounted, entries=None):
    target = Path(record["mount_point"])
    need(cm.valid_path(str(target)) and Path("/mnt/nas") in target.parents, "unsafe-mount-path")
    rows = mount_entries() if entries is None else entries
    exact = [r for r in rows if r[0] == target]
    need(not any(target in r[0].parents for r in rows), "nested-mount-reference")
    if mounted:
        need(len(exact) == 1 and exact[0][2:] == ("/", "cifs", "//" + record["server"] + "/" + record["name"]),
             "mount-identity-unverified")
        need(sum(r[1] == exact[0][1] for r in rows) == 1, "mount-device-shared")
    else:
        need(not exact, "mount-still-present")


def unmount(record):
    # No lazy/force, no signal to a process, no systemctl stop.
    result = subprocess.run(["/usr/bin/umount", "--", record["mount_point"]], env=ENV,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=45)
    return result.returncode == 0


def artifacts(record):
    config = watcher.LOCAL_RECORDS / (record["id"] + ".conf")
    unit = units.UNIT_DIR / units.unit_name(record["id"])
    cred, manifest = credentials.paths(record, credentials.BASE)
    return config, unit, cred, manifest


def removal_preflight(record, node):
    config, unit, cred, manifest = artifacts(record)
    credentials.private_dir(config.parent.parent)
    credentials.private_dir(config.parent)
    credentials.protected_read(config)
    # Unit identity verified separately by share_apply.verify_unit.
    need(credentials.readiness(record, node) == "provisioned", "credential-not-provisioned")
    return config, unit, cred, manifest


def remove(prepared):
    # Never remove the mount directory or anything on the NAS.
    # A partial failure is uncertain, with no automatic replay or rollback.
    for path in prepared:
        path.unlink()
    subprocess.run(["/usr/bin/systemctl", "daemon-reload"], env=ENV, timeout=15, check=True,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def verify_removed(record):
    paths = artifacts(record)
    need(not any(os.path.lexists(p) for p in paths), "removal-artifacts-remain")
    props = units.show_unit(paths[1].name)
    need(props["LoadState"] == "not-found" and props["ActiveState"] == "inactive"
         and not props["FragmentPath"] and not props["DropInPaths"]
         and props["UnitFileState"] in ("", "not-found"), "removal-unit-remains")
