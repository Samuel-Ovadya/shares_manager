#!/usr/bin/env python3
"""Read-only startup-policy preflight for a locally registered share.

This is not an authorization token or an executable reconciliation plan.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

import config_manager as cm
import watcher

UNIT_DIR = Path("/etc/systemd/system")
PROPERTIES = ("Names", "LoadState", "ActiveState", "SubState", "FragmentPath",
              "DropInPaths", "UnitFileState", "NeedDaemonReload")
MAX_UNIT = 8192


def need(condition, reason):
    cm.require(condition, reason)


def unit_name(sid):
    need(cm.matches(cm.ID, sid), "invalid-share-id")
    return "share-manager@" + sid + ".service"


def expected_unit(sid, name, cli):
    unit_name(sid)
    need(cm.matches(cm.NAME, name), "invalid-share-name")
    need(re.fullmatch(r"/[A-Za-z0-9_./-]+", str(cli)) is not None,
         "unsupported-cli-path")
    return (f"[Unit]\nDescription=Mount DSM SMB share: {name} ({sid})\n"
            "Wants=network-online.target\nAfter=network-online.target\n\n"
            f"[Service]\nType=oneshot\nExecStart={cli} mount {sid}\n"
            f"ExecStop={cli} unmount {sid}\nRemainAfterExit=yes\n\n"
            "[Install]\nWantedBy=multi-user.target\n").encode()


def read_unit(path):
    for parent in path.parents:
        st = parent.lstat()
        need(stat.S_ISDIR(st.st_mode) and st.st_uid == 0
             and not st.st_mode & 0o022, "unsafe-unit-directory")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(stream.fileno())
        need(stat.S_ISREG(st.st_mode) and st.st_uid == 0
             and not st.st_mode & 0o022 and st.st_nlink == 1, "unsafe-unit-file")
        data = stream.read(MAX_UNIT + 1)
        need(len(data) <= MAX_UNIT, "unit-file-too-large")
        return data


def show_unit(unit):
    result = subprocess.run(
        ["/usr/bin/systemctl", "show", "--no-pager",
         *["--property=" + p for p in PROPERTIES], unit],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env={"PATH": "/usr/bin:/bin", "LANG": "C", "HOME": "/root"},
        timeout=5, check=True)
    need(len(result.stdout) <= MAX_UNIT, "unit-properties-too-large")
    props = {}
    for line in result.stdout.decode("utf-8").splitlines():
        key, separator, value = line.partition("=")
        need(separator and key in PROPERTIES and key not in props,
             "invalid-unit-properties")
        props[key] = value
    need(set(props) == set(PROPERTIES), "incomplete-unit-properties")
    return props


def share_state(observation, sid, node, *, mode="standalone"):
    need(observation.get("ok") is True and observation.get("read_only") is True
         and observation.get("node") == node and observation.get("mode") == mode,
         "invalid-observation")
    need(observation["warning_count"] == 0, "inventory-warnings")
    rows = [s for s in observation["shares"] if s["id"] == sid]
    need(len(rows) == 1, "share-not-found")
    row = rows[0]
    need(row["assignment"] == "assigned" and row["registration"] == "present"
         and row["identity_matches"] is True, "share-not-verified")
    need(set(row["findings"]) <= {"startup-policy-drift","mount-drift"}, "other-share-findings")
    actual = row["observed"]
    need((actual["mount_state"] == "matching" and actual["mounted"] is True)
         or (actual["mount_state"] == "absent" and actual["mounted"] is False
             and actual["service_active"] == "inactive"),
         "mount-not-verified")
    need(row["mount_policy"] in cm.POLICIES and
         type(actual["service_enabled"]) is bool, "unknown-startup-policy")
    need(actual["unit_file_state"] == ("enabled" if actual["service_enabled"] else "disabled"),
         "unsupported-unit-file-state")
    need(actual["service_active"] in ("active", "inactive"), "unsupported-service-state")
    return {"node": node, "share_id": sid,
            "catalog_fingerprint": observation["catalog_fingerprint"],
            "desired_revision": row["desired_revision"],
            "name": actual["name"], "server": actual["dsm_ip"],
            "mount_point": actual["mount_point"], "mount_policy": row["mount_policy"],
            "mount_state": actual["mount_state"], "service_active": actual["service_active"],
            "current_startup": actual["unit_file_state"],
            "desired_startup": "enabled" if row["mount_policy"] == "always" else "disabled"}


def inspect_unit(state, cli, read=read_unit, show=show_unit):
    unit = unit_name(state["share_id"])
    path = UNIT_DIR / unit
    expected = expected_unit(state["share_id"], state["name"], cli)
    data = read(path)
    need(data == expected, "unit-content-mismatch")
    props = show(unit)
    need(set(props) == set(PROPERTIES), "incomplete-unit-properties")
    need(props["Names"] == unit and props["FragmentPath"] == str(path)
         and props["LoadState"] == "loaded" and props["DropInPaths"] == ""
         and props["NeedDaemonReload"] == "no", "unit-identity-not-verified")
    need(props["UnitFileState"] == state["current_startup"], "startup-state-changed")
    need(props["ActiveState"] == state["service_active"]
         and (props["ActiveState"], props["SubState"]) in
         {("active", "exited"), ("inactive", "dead")}, "service-state-changed")
    need(read(path) == data, "unit-changed-during-inspection")
    return {"unit": unit, "unit_sha256": hashlib.sha256(data).hexdigest(),
            "active_state": props["ActiveState"], "sub_state": props["SubState"]}


def inspect(sid, *, mode="standalone", check_node=None, observe=None):
    need(os.geteuid() == 0, "preflight-requires-root")
    unit_name(sid)
    check_node = cm.check_standalone if check_node is None else check_node
    node = check_node()
    cli = watcher.trusted_cli()
    observe = watcher.observe if observe is None else observe
    first = share_state(observe(), sid, node, mode=mode)
    unit = inspect_unit(first, cli)
    second = share_state(observe(), sid, node, mode=mode)
    need(first == second and check_node() == node
         and watcher.trusted_cli() == cli and inspect_unit(second, cli) == unit,
         "preconditions-changed-during-inspection")
    return {"ok": True, "schema_version": 1, "read_only": True,
            "executable": False, "state": first, "unit": unit,
            "disposition": "consistent" if first["current_startup"] == first["desired_startup"]
            else "startup-policy-drift"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("share_id")
    args = parser.parse_args()
    try:
        result = inspect(args.share_id)
    except (cm.ConfigError, OSError, ValueError, subprocess.SubprocessError) as exc:
        result = {"ok": False, "schema_version": 1, "read_only": True,
                  "executable": False, "error": str(exc) if isinstance(exc, cm.ConfigError)
                  else "preflight-unavailable"}
    print(json.dumps(result, separators=(",", ":")))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
