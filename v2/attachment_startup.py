#!/usr/bin/env python3
"""Startup-only attachment policy and read-only boot verification.

A Proxmox attachment persists in the guest configuration. This unit verifies
it and the host mount; it never edits a guest, starts/stops one, or detaches.
"""
import argparse
from contextlib import ExitStack
from pathlib import Path
import os
from pathlib import Path
import subprocess
import sys

import attachment_manager as am
import config_manager as cm
import share_apply
import startup_apply
import startup_guard as units
import watcher

need = cm.require
VERIFY_PATH = ("/opt/pveshare-api/attachment_startup.py"
               if Path(__file__).resolve().parent == Path("/opt/pveshare-api")
               else "/opt/pveshare-watcher/attachment_startup.py")
ENV = share_apply.ENV
ACTIONS = {"attachment-enable-startup", "attachment-disable-startup"}


def unit_name(aid):
    need(cm.matches(cm.ID, aid), "invalid-attachment-id")
    return "share-attachment@" + aid + ".service"


def expected_unit(record):
    name = unit_name(record["id"])
    share = units.unit_name(record["share_id"])
    return (f"[Unit]\nDescription=Verify managed attachment {record['id']} before guest autostart\n"
            f"Requires={share}\nAfter=pve-cluster.service {share}\nBefore=pve-guests.service\n\n"
            f"[Service]\nType=oneshot\nExecStart=/usr/bin/python3 -B {VERIFY_PATH} verify {record['id']}\n"
            "TimeoutStartSec=90\n\n[Install]\nWantedBy=multi-user.target\n").encode()


def inspect_unit(record, row, read=units.read_unit, show=units.show_unit,
                 exists=os.path.lexists):
    """Recognize only our exact, policy-only unit; never adopt legacy units."""
    name = unit_name(record["id"])
    path = units.UNIT_DIR / name
    props = show(name)
    need(props["ActiveState"] == "inactive" and props["SubState"] == "dead"
         and not props["DropInPaths"], "attachment-unit-active-or-overridden")
    if not exists(path):
        need(props["LoadState"] == "not-found" and not props["FragmentPath"]
             and props["UnitFileState"] in ("", "not-found")
             and row["unit_file_state"] == "not-found" and row["service_enabled"] is False
             and row["service_active"] == "inactive", "attachment-unit-absence-unverified")
        return "absent"
    data = read(path)
    need(data == expected_unit(record), "attachment-unit-identity-mismatch")
    need(props["Names"] == name and props["LoadState"] == "loaded"
         and props["FragmentPath"] == str(path) and props["NeedDaemonReload"] == "no"
         and props["UnitFileState"] in ("enabled", "disabled")
         and row["unit_file_state"] == props["UnitFileState"]
         and row["service_enabled"] is (props["UnitFileState"] == "enabled")
         and row["service_active"] == "inactive" and read(path) == data,
         "attachment-unit-state-unverified")
    return props["UnitFileState"]


def dependency(record, share, node, obs, row, cli, inspect_share=units.inspect_unit, *, mode="standalone"):
    need(am.allowed_on(record,node),"guest-owner-not-allowed")
    need(record["desired_attached"] and record["startup_enabled"]
         and row["configured"] and not row.get("pending"), "attachment-startup-not-desired-or-configured")
    host = share_apply.checked_row(share, node, watcher.observe, obs, mode=mode)
    need(host["registration"] == "present"
         and host["observed"]["mount_state"] == "matching"
         and host["mount_policy"] in ("always", "on-demand"), "attachment-startup-share-not-ready")
    # An imported share already enabled at boot may have a private credential
    # but no provisioning manifest. Do not force credential replacement for an
    # existing boot dependency. New on-demand boot dependencies require binding.
    readiness = host["credential_readiness"]
    need(readiness == "provisioned" or (readiness == "unverified"
         and host["mount_policy"] == "always" and host["observed"]["service_enabled"] is True),
         "attachment-startup-credential-not-ready")
    # Confirm that the dependency invoked at boot is the exact managed unit.
    state = units.share_state(obs, share["id"], node, mode=mode)
    inspect_share(state, cli)
    return host


def systemctl(*args):
    subprocess.run(["/usr/bin/systemctl", *args], stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   env=ENV, timeout=15, check=True)


def change(record, current, enable):
    """Caller holds all infrastructure locks. Never use --now or ExecStop."""
    name = unit_name(record["id"])
    path = units.UNIT_DIR / name
    if enable:
        need(current in ("absent", "disabled"), "invalid-enable-state")
        if current == "absent":
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
            with os.fdopen(fd, "wb") as f:
                os.fchmod(f.fileno(), 0o644)
                f.write(expected_unit(record))
                f.flush()
                os.fsync(f.fileno())
            systemctl("daemon-reload")
        else:
            need(units.read_unit(path) == expected_unit(record), "unit-changed")
        systemctl("enable", name)
    else:
        need(current in ("enabled", "disabled"), "invalid-disable-state")
        need(units.read_unit(path) == expected_unit(record), "unit-changed")
        systemctl("disable", name)
        need(units.read_unit(path) == expected_unit(record), "unit-changed")
        path.unlink()
        systemctl("daemon-reload")


def boot_verify(aid):
    """Read-only check; no repair if desired or actual configuration drifted."""
    import attachment_apply
    need(os.geteuid() == 0 and cm.matches(cm.ID, aid), "invalid-boot-verification")
    import cluster_catalog as cc
    scope = cc.scope()
    node = scope.node
    with ExitStack() as stack:
        for path in startup_apply.LOCKS:
            stack.enter_context(cm.local_writer_lock(path))
        startup_apply.verify_cli()
        record = next((r for r in am.list_definitions() if r["id"] == aid), None)
        need(record is not None and am.owner(record, am.guest_owners()) == node,
             "attachment-owner-not-local")
        share = next((r for r in cm.list_definitions(cm.DEFAULT_DIRECTORY)
                      if r["id"] == record["share_id"]), None)
        need(share is not None, "share-definition-missing")
        obs = watcher.observe()
        row = attachment_apply.legacy_row(record, node, obs, mode=scope.mode)
        need(row is not None and row["service_enabled"] is True, "attachment-startup-not-enabled")
        dependency(record, share, node, obs, row, watcher.trusted_cli(), mode=scope.mode)
        need(cc.scope() == scope and am.owner(record, am.guest_owners()) == node,
             "attachment-owner-changed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["verify"])
    parser.add_argument("attachment_id")
    args = parser.parse_args()
    try:
        boot_verify(args.attachment_id)
    except (cm.ConfigError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        print("Attachment startup verification blocked or unavailable", file=sys.stderr)
        return 1
    print("Attachment startup dependency and persistent device verified")
    return 0


if __name__ == "__main__":
    sys.exit(main())
