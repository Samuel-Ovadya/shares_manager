"""Guarded startup-only action. Queue worker is the sole production caller."""
from contextlib import ExitStack
import os
import hashlib
import re
import subprocess

import config_manager as cm
import startup_guard as guard
import watcher

LOCKS = (cm.LOCK_FILE, cm.LOCK_DIRECTORY / "registration.lock",
         cm.LOCK_DIRECTORY / "attachments.lock")
# Only the reviewed CLI with the shared service-policy locking contract.
# New CLI releases must be explicitly reviewed and added here.
LOCK_COMPATIBLE_CLI = {"31f020eed0925e9c3c71065d50d55ddfaea1deacdd6ac33d85f7017c13e8fee9",
                       "061fc37bbb4a74c86666f8534d574f21786fa8c46bee75a7c84d0c8d2856fed1",
                       "20cb56dea493b8e42a41856c3b72774a5378ba185cdf156a91ace432d71d3ba7",
                       "fc8b651f9634c14300e8b511f7a7eb135c796a3b106c03ebdc83926b9f3d8ac9","71915311b31419f3083d67fe095e440b376b768f0d013d79bacac235df17f889",
                       "594041039652eb55d2bdb46a6763f24e0fbabe94a2577a2fa3f35eef47750a82",
                       "c5d6be8eb85c5b52134b64bfdc1ed92d2895a9731d7846ef698141344fe556a2"}
SHA = re.compile(r"[a-f0-9]{64}")
STATE_FIELDS = {"node", "share_id", "catalog_fingerprint", "desired_revision",
                "name", "server", "mount_point", "mount_policy", "mount_state",
                "service_active", "current_startup", "desired_startup"}


def validate_snapshot(snapshot, node, sid):
    need = cm.require
    need(isinstance(snapshot, dict) and set(snapshot) ==
         {"ok", "schema_version", "read_only", "executable", "state", "unit", "disposition"}
         and snapshot["ok"] is True and type(snapshot["schema_version"]) is int
         and snapshot["schema_version"] == 1 and snapshot["read_only"] is True
         and snapshot["executable"] is False, "invalid-startup-snapshot")
    s, u = snapshot["state"], snapshot["unit"]
    need(isinstance(s, dict) and set(s) == STATE_FIELDS and s["node"] == node
         and s["share_id"] == sid and cm.matches(cm.ID, sid)
         and cm.matches(cm.NODE, node) and cm.matches(SHA, s["catalog_fingerprint"])
         and type(s["desired_revision"]) is int and 1 <= s["desired_revision"] <= 2**53-1
         and cm.matches(cm.NAME, s["name"]) and cm.valid_server(s["server"])
         and cm.valid_path(s["mount_point"]) and s["mount_point"].startswith("/mnt/nas/")
         and isinstance(s["mount_policy"], str) and s["mount_policy"] in cm.POLICIES and (s["mount_state"] == "matching" or
              (s["mount_state"] == "absent" and s["service_active"] == "inactive"))
         and s["service_active"] in ("active", "inactive")
         and s["current_startup"] in ("enabled", "disabled")
         and s["desired_startup"] == ("enabled" if s["mount_policy"] == "always" else "disabled"),
         "invalid-startup-state")
    need(isinstance(u, dict) and set(u) == {"unit", "unit_sha256", "active_state", "sub_state"}
         and u["unit"] == guard.unit_name(sid) and cm.matches(SHA, u["unit_sha256"])
         and u["active_state"] == s["service_active"] and (u["active_state"], u["sub_state"])
         in (("active", "exited"), ("inactive", "dead")), "invalid-startup-unit")
    need(snapshot["disposition"] == ("consistent" if s["current_startup"] == s["desired_startup"]
                                     else "startup-policy-drift"), "invalid-startup-disposition")
    return snapshot


def result_for(snapshot):
    s, u = snapshot["state"], snapshot["unit"]
    return {"share_id": s["share_id"], "desired_revision": s["desired_revision"],
            "catalog_fingerprint": s["catalog_fingerprint"], "unit_sha256": u["unit_sha256"],
            "startup_before": s["current_startup"], "startup_after": s["desired_startup"],
            "changed": s["current_startup"] != s["desired_startup"]}


def set_policy(unit, desired):
    # Fixed argv; no start, stop, --now, arbitrary unit names or shell.
    cm.require(re.fullmatch(r"share-manager@[a-f0-9]{32}\.service", unit) is not None
               and desired in ("enabled", "disabled"), "invalid-action")
    subprocess.run(["/usr/bin/systemctl", "enable" if desired == "enabled" else "disable", unit],
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   env={"PATH": "/usr/bin:/bin", "LANG": "C", "HOME": "/root"},
                   timeout=15, check=True)


def verify_cli():
    cli = watcher.trusted_cli()
    with cli.open("rb") as stream:
        data = stream.read(256 * 1024 + 1)
    cm.require(len(data) <= 256 * 1024 and hashlib.sha256(data).hexdigest()
               in LOCK_COMPATIBLE_CLI, "cli-lock-contract-unverified")


def execute(snapshot, node, sid, check_approval, inspect=guard.inspect, change=set_policy,
            lock=cm.local_writer_lock, check_cli=verify_cli):
    """No effects until exact preconditions, locks and approval are rechecked."""
    attempted = False
    try:
        cm.require(os.geteuid() == 0, "apply-requires-root")
        validate_snapshot(snapshot, node, sid)
        with ExitStack() as stack:
            for path in LOCKS:
                stack.enter_context(lock(path))
            check_cli()
            before = validate_snapshot(inspect(sid), node, sid)
            cm.require(before == snapshot, "startup-preconditions-changed")
            check_approval()
            result = result_for(before)
            if not result["changed"]:
                return "succeeded", "startup-already-consistent", result
            attempted = True
            change(before["unit"]["unit"], before["state"]["desired_startup"])
            check_cli()
            after = validate_snapshot(inspect(sid), node, sid)
            expected = {**before, "state": {**before["state"],
                        "current_startup": before["state"]["desired_startup"]},
                        "disposition": "consistent"}
            cm.require(after == expected, "startup-postcondition-failed")
            return "succeeded", "startup-policy-reconciled", result
    except (cm.ConfigError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        if attempted:
            return "uncertain", "startup-outcome-uncertain", None
        return "blocked", "startup-preconditions-failed", None
