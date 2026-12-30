"""Explicit single-node registration and mount actions; no automatic repair."""
from contextlib import ExitStack
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess

import config_manager as cm
import credential_guard as credentials
import startup_apply
import startup_guard as units
import watcher
import share_teardown as teardown

ACTIONS = {"share-register", "share-mount", "share-unmount", "share-remove"}
FILE_MODES = ("0666", "0766", "0777")
ENV = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
       "LANG": "C.UTF-8", "HOME": "/root"}
need = cm.require


def checked_row(record, node, observe, observation=None, *, mode="standalone"):
    observation = observe() if observation is None else observation
    need(observation["ok"] is True and observation["read_only"] is True
         and observation["node"] == node and observation["mode"] == mode
         and observation["warning_count"] == 0
         and observation["inventory_complete_for_absence"] is True,
         "inventory-not-verified")
    rows = [row for row in observation["shares"] if row["id"] == record["id"]]
    need(len(rows) == 1 and rows[0]["assignment"] == "assigned"
         and rows[0]["desired_revision"] == record["revision"]
         and rows[0]["desired"] == {k: record[k] for k in ("name", "server", "mount_point")},
         "share-not-verified")
    row = rows[0]
    need(row["registration"] in ("present", "absent")
         and (row["registration"] == "absent" or row["identity_matches"] is True)
         and not set(row["findings"]) & {"identity-conflict", "mount-conflict", "unknown-mount"},
         "share-conflict")
    return row


def empty_mount_path(value, root=Path("/mnt/nas"), mountinfo=None):
    """Authorize an empty, canonical local directory, never cover data or a mount."""
    path = Path(value)
    need(cm.valid_path(value) and root in path.parents, "unsafe-mount-path")
    # Reject mount ancestors under the managed root and nested mounts before
    # touching the leaf, avoiding probes into an unexpected network filesystem.
    if mountinfo is None:
        with open("/proc/self/mountinfo", encoding="utf-8") as f:
            mountinfo = f.read(watcher.MAX_OUTPUT + 1)
    need(0 < len(mountinfo) <= watcher.MAX_OUTPUT, "mountinfo-unverified")
    for line in mountinfo.splitlines():
        fields, sep, _ = line.partition(" - ")
        fields = fields.split()
        need(sep and len(fields) >= 6, "mountinfo-unverified")
        mounted = Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4]))
        need(not (mounted == path or path in mounted.parents
                  or (mounted in path.parents and (mounted == root or root in mounted.parents))),
             "mount-path-occupied")
    for parent in reversed(path.parents):
        st = parent.lstat()
        need(stat.S_ISDIR(st.st_mode) and st.st_uid == 0 and not st.st_mode & 0o022,
             "unsafe-mount-parent")
    if os.path.lexists(path):
        st = path.lstat()
        need(stat.S_ISDIR(st.st_mode) and st.st_uid == 0 and not st.st_mode & 0o022,
             "unsafe-mount-directory")
        with os.scandir(path) as entries:
            need(next(entries, None) is None, "mount-directory-not-empty")
    return path


def config_bytes(record):
    # Existing CLI parses its printf %q format without eval. Escape every
    # non-simple character, including whitespace and quotes.
    def quote(value):
        return "".join(c if c.isascii() and (c.isalnum() or c in "._/-:") else "\\" + c
                       for c in value)
    fields = {"SHARE_ID": record["id"], "DSM_IP": record["server"],
              "SHARE_NAME": record["name"], "MOUNT_POINT": record["mount_point"],
              # Legacy presence-only field; CIFS reads the bound credential file.
              "USERNAME": "provisioned"}
    return "".join(k + "=" + quote(v) + "\n" for k, v in fields.items()).encode()


def verify_unit(row, record, cli):
    actual = row["observed"]
    need(type(actual["service_enabled"]) is bool, "startup-unknown")
    units.inspect_unit({"share_id": record["id"], "name": record["name"],
                        "current_startup": actual["unit_file_state"],
                        "service_active": actual["service_active"]}, cli)


def registration_preflight(record, cli):
    credentials.private_dir(watcher.LOCAL_RECORDS.parent)
    credentials.private_dir(watcher.LOCAL_RECORDS)
    config = watcher.LOCAL_RECORDS / (record["id"] + ".conf")
    unit = units.UNIT_DIR / units.unit_name(record["id"])
    for directory in unit.parents:
        st = directory.lstat()
        need(stat.S_ISDIR(st.st_mode) and st.st_uid == 0 and not st.st_mode & 0o022,
             "unsafe-unit-directory")
    need(not os.path.lexists(config) and not os.path.lexists(unit), "registration-artifact-exists")
    props = units.show_unit(unit.name)
    need(props["LoadState"] == "not-found" and props["ActiveState"] == "inactive"
         and not props["FragmentPath"] and not props["DropInPaths"]
         and props["UnitFileState"] in ("", "not-found"), "unit-already-exists")
    return config, unit, units.expected_unit(record["id"], record["name"], cli)


def register(record, prepared, path):
    config, unit, payload = prepared
    path.mkdir(mode=0o755, exist_ok=True)
    # Co-operating writers are locked. Never overwrite existing artifacts.
    # A crash between publications deliberately requires manual inspection.
    credentials.publish_new(config, config_bytes(record))
    credentials.publish_new(unit, payload)
    os.chmod(unit, 0o644)
    subprocess.run(["/usr/bin/systemctl", "daemon-reload"], env=ENV,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=15, check=True)


def mount_dependencies():
    # Avoid the legacy script's dependency installation path in queued actions.
    for binary in ("mount.cifs", "fuser", "python3"):
        need(shutil.which(binary, path=ENV["PATH"]) is not None, "mount-dependencies-missing")


def mount_cli(cli, sid, *, file_mode=None):
    mount_dependencies()
    args = [str(cli), "--json", "mount", sid]
    if file_mode is not None:
        need(isinstance(file_mode, str) and file_mode in FILE_MODES, "invalid-file-mode")
        args.extend(["--file-mode", file_mode])
    p = subprocess.Popen(args, env=ENV,
                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        output, _ = p.communicate(timeout=60)
        reply = cm.strict_json(output, 65536)
        need(isinstance(reply, dict) and reply.get("resource") == {"type": "share", "id": sid}
             and type(reply.get("exit_code")) is int and reply["exit_code"] == p.returncode
             and reply.get("ok") is (p.returncode == 0), "mount-result-unverified")
        if p.returncode == 0:
            return "mounted"
        code = reply.get("result_code")
        need(code in ("access-denied", "credential-missing", "mount-failed"),
             "mount-result-unverified")
        return code
    finally:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        p.wait()


def execute(action, node, sid, check_request, observe=watcher.observe,
            lock=cm.local_writer_lock, check_cli=startup_apply.verify_cli,
            get_record=credentials.assigned_record, get_cli=watcher.trusted_cli,
            readiness=credentials.readiness, mount=mount_cli, path_check=empty_mount_path,
            preflight=registration_preflight, create=register, unit_check=verify_unit,
            dependencies=mount_dependencies, dependency_check=teardown.dependencies_clear,
            mount_safety=teardown.mount_safe, unmount=teardown.unmount,
            remove_preflight=teardown.removal_preflight, remove=teardown.remove,
            removed_check=teardown.verify_removed, set_startup=startup_apply.set_policy, *, mode="standalone", check_node=None, file_mode=None):
    attempted = False
    check_node = cm.check_standalone if check_node is None else check_node
    try:
        need(file_mode is None or (action == "share-mount" and isinstance(file_mode, str)
                                     and file_mode in FILE_MODES), "invalid-file-mode")
        need(action in ACTIONS and os.geteuid() == 0 and check_node() == node,
             "invalid-action")
        with ExitStack() as outer:
            for path in startup_apply.LOCKS[:2]:
                outer.enter_context(lock(path))
            check_cli()
            cli = get_cli()
            record = get_record(sid, node)
            need(record["id"] == sid, "invalid-share-identity")
            result = {"share_id": sid, "changed": False}
            with lock(startup_apply.LOCKS[2]):
                observation = observe()
                row = checked_row(record, node, observe, observation, mode=mode)
                check_request()
                if action in ("share-unmount", "share-remove"):
                    try:
                        dependency_check(record, node, observation)
                    except (cm.ConfigError, OSError, ValueError):
                        return "blocked", "share-dependency-not-cleared", None
                    if row["registration"] == "absent":
                        need(action == "share-remove", "share-not-registered")
                        mount_safety(record, False)
                        removed_check(record)
                        return "succeeded", "share-already-removed", result
                    actual = row["observed"]
                    mounted = actual["mount_state"] == "matching"
                    need(actual["mount_state"] in ("matching", "absent"), "mount-state-unknown")
                    mount_safety(record, mounted)
                    if action == "share-unmount":
                        if not mounted:
                            return "succeeded", "share-already-unmounted", result
                        check_request()
                        attempted = True
                        success = unmount(record)
                        after = checked_row(record, node, observe, mode=mode)
                        need(after["registration"] == "present", "registration-changed")
                        if success:
                            need(after["observed"]["mount_state"] == "absent", "unmount-unverified")
                            mount_safety(record, False)
                            return "succeeded", "share-unmounted", {**result, "changed": True}
                        need(after["observed"]["mount_state"] == "matching", "unmount-unverified")
                        return "failed", "unmount-failed", None
                    need(not mounted and actual["service_enabled"] is False
                         and actual["unit_file_state"] == "disabled"
                         and actual["service_active"] == "inactive", "removal-precondition")
                    unit_check(row, record, cli)
                    prepared = remove_preflight(record, node)
                    check_request()
                    attempted = True
                    remove(prepared)
                    after = checked_row(record, node, observe, mode=mode)
                    need(after["registration"] == "absent", "removal-unverified")
                    mount_safety(record, False)
                    removed_check(record)
                    return "succeeded", "share-removed", {**result, "changed": True}
                if action == "share-mount" and row["registration"] == "present" and row["observed"]["mount_state"] == "matching":
                    need(file_mode is None, "share-already-mounted-mode-unchanged")
                    return "succeeded", "share-already-mounted", result
                if readiness(record, node) != "provisioned":
                    return "blocked", "credential-not-provisioned", None
                if action == "share-register":
                    if row["registration"] == "present":
                        unit_check(row, record, cli)
                        return "succeeded", "share-already-registered", result
                    need(row["findings"] == ["missing-registration"], "registration-not-verified")
                    path = path_check(record["mount_point"])
                    prepared = preflight(record, cli)
                    check_request()
                    attempted = True
                    create(record, prepared, path)
                    after = checked_row(record, node, observe, mode=mode)
                    need(after["registration"] == "present" and after["observed"]["mount_state"] == "absent"
                         and after["observed"]["service_enabled"] is False
                         and after["observed"]["service_active"] == "inactive"
                         and readiness(record, node) == "provisioned", "registration-postcondition")
                    unit_check(after, record, cli)
                    # Initial explicit Always policy enables the boot unit, but
                    # never starts it or mounts the NAS as part of registration.
                    if after["mount_policy"] == "always":
                        check_request()
                        set_startup(units.unit_name(sid),"enabled")
                        final = checked_row(record,node,observe,mode=mode)
                        need(final["registration"] == "present"
                             and final["observed"]["mount_state"] == "absent"
                             and final["observed"]["service_enabled"] is True
                             and final["observed"]["service_active"] == "inactive","registration-startup-postcondition")
                        unit_check(final,record,cli)
                    return "succeeded", "share-registered", {**result, "changed": True}
                need(row["registration"] == "present" and row["observed"]["mount_state"] == "absent",
                     "mount-precondition")
                path_check(record["mount_point"])
                dependencies()
                check_request()
            # CLI itself acquires attachments.lock; retaining it here deadlocks.
            # Global and registration locks still prevent catalog/credential edits.
            attempted = True
            outcome = mount(cli, sid, **({"file_mode": file_mode} if file_mode is not None else {}))
            with lock(startup_apply.LOCKS[2]):
                after = checked_row(record, node, observe, mode=mode)
                need(after["registration"] == "present", "mount-postcondition")
                if outcome == "mounted":
                    need(after["observed"]["mount_state"] == "matching", "mount-postcondition")
                    return "succeeded", "share-mounted", {**result, "changed": True}
                need(after["observed"]["mount_state"] == "absent", "mount-postcondition")
                return "failed", outcome, None
    except (cm.ConfigError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        if attempted:
            return "uncertain", "share-outcome-uncertain", None
        return "blocked", "share-preconditions-failed", None
