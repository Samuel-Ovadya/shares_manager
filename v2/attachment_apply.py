"""Explicit standalone attachment lifecycle; desired records are queue-bound."""
from contextlib import ExitStack
import os
from pathlib import Path
import signal
import subprocess

import attachment_manager as am
import attachment_startup as policy
import config_manager as cm
import share_apply
import share_teardown
import startup_apply
import startup_guard as units
import watcher

NEW_ACTIONS = {"attachment-restart-attach", "attachment-stage", "attachment-cancel-pending"}
ACTIONS = NEW_ACTIONS | {"attachment-register", "attachment-attach", "attachment-detach", "attachment-remove"} | policy.ACTIONS
need = cm.require
BLOCK_REASONS = {"guest-not-stopped", "guest-owner-changed", "guest-owner-not-allowed",
    "guest-path-still-referenced", "vm-device-still-referenced", "vm-mapping-still-referenced",
    "attachment-unit-remains", "attachment-unit-active-or-overridden", "attachment-unit-identity-mismatch",
    "attachment-unit-state-unverified", "attachment-unit-absence-unverified",
    "attachment-startup-not-inactive", "attachment-still-attached", "attachment-runtime-still-present", "attachment-inventory-unverified",
    "attachment-identity-unverified", "attachment-not-desired", "attachment-detach-not-desired",
    "share-not-mounted", "share-not-registered", "guest-power-state-unverified",
    "guest-not-running", "guest-power-operation-unsupported", "guest-locked-or-ha",
    "guest-pending-changes", "attachment-not-pending"}
ENV = share_apply.ENV
LEGACY = cm.PVE_ROOT / "share-manager" / "attachments"


def _guest_state(record, node):
    """Fixed owner-local native status; never use a guest agent or accept argv."""
    typ = "lxc" if record["type"] == "lxc" else "qemu"
    path = cm.PVE_ROOT / "nodes" / node / ("lxc" if typ == "lxc" else "qemu-server") / (record["vmid"] + ".conf")
    raw = share_teardown.read_config(path)
    current = raw.split("\n[", 1)[0]
    ha = cm.PVE_ROOT / "ha" / "resources.cfg"
    # Refuse any HA-managed guest. Neither the power sequence nor pending
    # staging participates in the HA resource manager.
    import re
    if re.search(r"(?m)^lock:", current) or (ha.exists() and
        re.search(r"(?m)^(?:vm|ct):\s*" + re.escape(record["vmid"]) + r"\s*$",
                  share_teardown.read_config(ha))):
        return "locked"
    reply = subprocess.run(["/usr/bin/pvesh", "get",
        "/nodes/"+node+"/"+typ+"/"+record["vmid"]+"/status/current", "--output-format", "json"],
        env=ENV, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, timeout=8, check=True)
    status = cm.strict_json(reply.stdout, 65536)
    if status.get("status") == "stopped":
        return "stopped"
    if status.get("status") == "running" and (typ == "lxc" or status.get("qmpstatus") == "running"):
        return "running"
    return "unknown"


def guest_state(record,node):
    try:
        return _guest_state(record,node)
    except (cm.ConfigError,OSError,ValueError,KeyError,TypeError,AttributeError,subprocess.SubprocessError):
        return "unknown"


def power(record, verb):
    need(verb in ("shutdown", "start"), "guest-power-operation-unsupported")
    binary = "/usr/sbin/pct" if record["type"] == "lxc" else "/usr/sbin/qm"
    args = [binary, verb, record["vmid"]]
    if verb == "shutdown":
        args += ["--timeout", "60", "--forceStop", "0"]
    subprocess.run(args, env=ENV, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=80, check=True)


def stopped(record):
    binary = "/usr/sbin/pct" if record["type"] == "lxc" else "/usr/sbin/qm"
    result = subprocess.run([binary, "status", record["vmid"]], env=ENV,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, timeout=5, check=True)
    need(result.stdout.strip() == b"status: stopped", "guest-not-stopped")


def no_device(record, share, node):
    # A detached record is not sufficient negative evidence after partial CLI
    # failure. Inspect guest config including pending/snapshot text, and the
    # deterministic VM mapping tag separately.
    typ = "lxc" if record["type"] == "lxc" else "qemu-server"
    config = share_teardown.read_config(cm.PVE_ROOT/"nodes"/node/typ/(record["vmid"]+".conf"))
    if record["type"] == "lxc":
        host = Path(share["mount_point"]) / record["subdir"]
        need(not share_teardown.path_reference(config, host)
             and not share_teardown.path_reference(config, Path(record["guest_path"])),
             "guest-path-still-referenced")
    else:
        tag = "sm"+record["id"][:12]
        need(tag not in config, "vm-device-still-referenced")
        mappings = cm.PVE_ROOT/"mapping"/"directory.cfg"
        if os.path.lexists(mappings):
            need(tag not in share_teardown.read_config(mappings), "vm-mapping-still-referenced")


def no_unit(record):
    name = "share-attachment@"+record["id"]+".service"
    need(not os.path.lexists(units.UNIT_DIR/name), "attachment-unit-remains")
    props = units.show_unit(name)
    need(props["LoadState"] == "not-found" and props["ActiveState"] == "inactive"
         and not props["FragmentPath"] and not props["DropInPaths"]
         and props["UnitFileState"] in ("", "not-found"), "attachment-unit-remains")


def legacy_row(record, node, obs, *, mode="standalone"):
    need(obs["ok"] is True and obs["read_only"] is True and obs["mode"] == mode
         and obs["node"] == node and obs["warning_count"] == 0
         and obs["inventory_complete_for_absence"] is True, "attachment-inventory-unverified")
    rows = [a["observed"] for a in obs["attachments"]]
    row = next((r for r in rows if r["id"] == record["id"]), None)
    for r in rows:
        if r["id"] != record["id"]:
            need(not am.conflicts(record, r), "legacy-attachment-conflict")
    if row is not None:
        need(am.same_identity(record, row) and row["owner_node"] == node
             and row["ownership"] == "local" and row["slot_conflict"] is False
             and type(row["configured"]) is bool and row["configured"] == row["recorded_attached"]
             and (record["type"] == "lxc" or not row["configured"] or row["mapping_matches"] is True)
             and row["mapping_matches"] is not False, "attachment-identity-unverified")
    return row


def inactive(row):
    need(row["service_enabled"] is False and row["service_active"] == "inactive"
         and row["unit_file_state"] in ("not-found", "disabled"), "attachment-startup-not-inactive")


def invoke(cli, action, record):
    sid=record["id"]
    if action == "attachment-register":
        args=["attachment","--id",sid,"--share",record["share_id"],"--vmid",record["vmid"],
              "--type",record["type"],"--subdir",record["subdir"] or ".","--instance",record["guest_instance"]]
        if record["guest_path"]:
            args.extend(["--guest-path",record["guest_path"]])
    else:
        if action == "attachment-stage":
            args=["attach",sid,"--defer"]
        elif action == "attachment-cancel-pending":
            args=["detach",sid,"--cancel-pending"]
        else:
            args=["attach" if action in ("attachment-attach","attachment-restart-attach") else "detach",sid,"--require-stopped"]
    p=subprocess.Popen([str(cli),"--json",*args], env=ENV, stdin=subprocess.DEVNULL,
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        raw,_=p.communicate(timeout=75)
        reply=cm.strict_json(raw,65536)
        need(p.returncode == 0 and reply.get("ok") is True and reply.get("exit_code") == 0
             and reply.get("resource")=={"type":"attachment","id":sid}, "attachment-cli-unverified")
    finally:
        try:
            os.killpg(p.pid,signal.SIGKILL)
        except ProcessLookupError:
            pass
        p.wait()


def erase(record, row, *, recheck=lambda:None, legacy_directory=LEGACY, desired_directory=am.DIRECTORY):
    # No legacy remove command: it can stop services and detach implicitly.
    # This is only metadata deletion, under all three infrastructure locks.
    old=legacy_directory/(record["id"]+".conf")
    desired=desired_directory/(record["id"]+".json")
    need(cm.read_json(desired)==record,"attachment-definition-changed")
    if row is not None:
        share_teardown.read_config(old)
        recheck()
        old.unlink()
    else:
        need(not os.path.lexists(old),"attachment-record-unverified")
    recheck()
    desired.unlink()


def execute(action,node,aid,check_request,observe=watcher.observe,lock=cm.local_writer_lock,
            check_cli=startup_apply.verify_cli,get_cli=watcher.trusted_cli,
            definitions=am.list_definitions,shares=None,owners=am.guest_owners,
            check_stopped=stopped,check_no_device=no_device,check_no_unit=no_unit,
            call=invoke,delete=erase,inspect_policy=policy.inspect_unit,
            change_policy=policy.change,check_dependency=policy.dependency, *, mode="standalone", check_node=None, read_state=guest_state, run_power=power):
    attempted=False
    shutdown_done=False
    device_attempted=False
    device_call_succeeded=False
    start_attempted=False
    record=None
    check_node = cm.check_standalone if check_node is None else check_node
    try:
        need(action in ACTIONS and os.geteuid()==0 and check_node()==node
             and (mode=="standalone" or action!="attachment-remove" or delete is not erase),"invalid-action")
        need(mode=="standalone" or action not in NEW_ACTIONS,"guest-power-operation-unsupported")
        with ExitStack() as outer:
            outer.enter_context(lock(cm.LOCK_FILE))
            # Registration CLI acquires registration itself. Attach/detach only
            # acquire attachments.lock; keep registration locked during them.
            if action!="attachment-register":
                outer.enter_context(lock(startup_apply.LOCKS[1]))
            check_cli()
            cli=get_cli()
            record=next((r for r in definitions() if r["id"]==aid),None)
            need(record is not None,"attachment-not-defined")
            am.validate(record)
            need(action in am.CLEANUP_ACTIONS or am.secure_guest_path(record["guest_path"],record["type"]),"guest-path-must-be-under-mnt")
            need(am.allowed_on(record,node) or action in am.CLEANUP_ACTIONS,"guest-owner-not-allowed")
            records=cm.list_definitions(cm.DEFAULT_DIRECTORY) if shares is None else shares()
            share=next((r for r in records if r["id"]==record["share_id"]),None)
            need(share is not None,"share-not-defined")
            def check_owner():
                need(check_node()==node and am.owner(record,owners())==node,"guest-owner-changed")
            check_owner()
            result={"attachment_id":aid,"changed":False}
            with ExitStack() as inner:
                if action=="attachment-register":
                    inner.enter_context(lock(startup_apply.LOCKS[1]))
                inner.enter_context(lock(startup_apply.LOCKS[2]))
                obs=observe()
                row=legacy_row(record,node,obs,mode=mode)
                check_request()
                if action in policy.ACTIONS:
                    enable=action=="attachment-enable-startup"
                    need(record["startup_enabled"] is enable and row is not None,
                         "attachment-startup-not-desired")
                    if enable:
                        need(not row.get("pending"),"attachment-not-pending")
                        check_dependency(record,share,node,obs,row,cli)
                    current=inspect_policy(record,row)
                    target="enabled" if enable else "absent"
                    if current==target:
                        return "succeeded",("attachment-startup-already-enabled" if enable
                                            else "attachment-startup-already-disabled"),result
                    check_owner()
                    check_request()
                    attempted=True
                    change_policy(record,current,enable)
                    check_owner()
                    post=observe()
                    after=legacy_row(record,node,post,mode=mode)
                    need(after is not None and
                         {k:v for k,v in row.items() if k not in ("service_enabled","unit_file_state","service_active")}
                         == {k:v for k,v in after.items() if k not in ("service_enabled","unit_file_state","service_active")},
                         "attachment-device-postcondition")
                    need(inspect_policy(record,after)==target,"attachment-startup-postcondition")
                    if enable:
                        check_dependency(record,share,node,post,after,cli)
                    return "succeeded",("attachment-startup-enabled" if enable else
                                        "attachment-startup-disabled"),{**result,"changed":True}
                if action in ("attachment-register","attachment-attach","attachment-stage","attachment-restart-attach"):
                    host=share_apply.checked_row(share,node,observe,obs,mode=mode)
                    need(host["registration"]=="present","share-not-registered")
                if action=="attachment-register":
                    if row is not None:
                        return "succeeded","attachment-already-registered",result
                    check_no_unit(record)
                    check_no_device(record,share,node)
                elif action in ("attachment-attach","attachment-stage","attachment-restart-attach"):
                    need(record["desired_attached"] and row is not None,"attachment-not-desired")
                    need(host["observed"]["mount_state"]=="matching","share-not-mounted")
                    if row["configured"]:
                        need(action=="attachment-attach" and not row.get("pending"),"attachment-identity-unverified")
                        return "succeeded","attachment-already-attached",result
                    inactive(row)
                    if action=="attachment-attach":
                        check_stopped(record)
                    else:
                        need(action!="attachment-stage" or record["type"]=="vm","guest-power-operation-unsupported")
                        state=read_state(record,node)
                        need(state=="running","guest-not-running")
                        if action=="attachment-restart-attach":
                            cfg=share_teardown.read_config(cm.PVE_ROOT/"nodes"/node/
                                ("lxc" if record["type"]=="lxc" else "qemu-server")/(record["vmid"]+".conf"))
                            need("[PENDING]" not in cfg.upper(),"guest-pending-changes")
                    check_no_device(record,share,node)
                elif action=="attachment-cancel-pending":
                    need(not record["desired_attached"] and not record["startup_enabled"],"attachment-detach-not-desired")
                    need(record["type"]=="vm" and row is not None and row.get("pending") is True,"attachment-not-pending")
                    need(read_state(record,node) in ("running","stopped"),"guest-locked-or-ha")
                    inactive(row)
                else:
                    need(not record["desired_attached"] and not record["startup_enabled"],
                         "attachment-detach-not-desired")
                    if row is not None:
                        inactive(row)
                    if action=="attachment-detach":
                        need(row is None or not row.get("pending"),"attachment-not-pending")
                        check_stopped(record)
                        need(row is not None,"attachment-not-registered")
                        if not row["configured"]:
                            check_no_device(record,share,node)
                            return "succeeded","attachment-already-detached",result
                    else:
                        # Metadata-only removal never modifies a guest. Do not
                        # require a shutdown when the configuration, mapping and
                        # startup unit are already absent. Known live runtime
                        # evidence still prevents removal.
                        need(row is None or not row["configured"],"attachment-still-attached")
                        need(row is None or row["runtime"] in ("absent","unknown"),"attachment-runtime-still-present")
                        check_no_device(record,share,node)
                        check_no_unit(record)
                        check_owner()
                        check_request()
                        attempted=True
                        delete(record,row)
                        need(not any(r["id"]==aid for r in definitions()),"attachment-definition-remains")
                        need(legacy_row(record,node,observe(),mode=mode) is None,"attachment-registration-remains")
                        check_no_device(record,share,node)
                        check_no_unit(record)
                        return "succeeded","attachment-removed",{**result,"changed":True}
                check_owner()
                check_request()
            # Existing CLI obtains its own locks. No retry on partial failure.
            if action=="attachment-restart-attach":
                check_owner()
                check_request()
                need(read_state(record,node)=="running","guest-not-running")
                attempted=True
                run_power(record,"shutdown")
                check_stopped(record)
                shutdown_done=True
                check_owner()
                check_request()
            attempted=True
            device_attempted=True
            call(cli,action,record)
            device_call_succeeded=True
            with ExitStack() as post:
                if action=="attachment-register":
                    post.enter_context(lock(startup_apply.LOCKS[1]))
                post.enter_context(lock(startup_apply.LOCKS[2]))
                check_owner()
                post_observation=observe()
                after=legacy_row(record,node,post_observation,mode=mode)
                if action in ("attachment-register","attachment-attach","attachment-stage"):
                    host=share_apply.checked_row(share,node,observe,post_observation,mode=mode)
                    need(host["registration"]=="present" and (action=="attachment-register"
                         or host["observed"]["mount_state"]=="matching"),"share-postcondition")
                need(after is not None and after["configured"]==(action in ("attachment-attach","attachment-stage","attachment-restart-attach")),
                     "attachment-postcondition")
                if action not in ("attachment-attach","attachment-stage","attachment-restart-attach"):
                    check_no_device(record,share,node)
                if action in ("attachment-attach","attachment-detach","attachment-restart-attach"):
                    check_stopped(record)
                    need(not after.get("pending"),"attachment-postcondition")
                if action=="attachment-stage":
                    need(after.get("pending") is True or read_state(record,node)=="stopped","attachment-stage-unverified")
                if action=="attachment-restart-attach":
                    # Restore the original power state, even if the share
                    # becomes unavailable after the verified device change.
                    check_owner()
                    need(read_state(record,node)=="stopped","guest-power-state-unverified")
                    start_attempted=True
                    run_power(record,"start")
                    need(read_state(record,node)=="running","guest-power-state-unverified")
                return "succeeded",{"attachment-register":"attachment-registered",
                                    "attachment-attach":"attachment-attached",
                                    "attachment-stage":"attachment-staged",
                                    "attachment-cancel-pending":"attachment-pending-cancelled",
                                    "attachment-restart-attach":"attachment-attached-and-started",
                                    "attachment-detach":"attachment-detached"}[action],{**result,"changed":True}
    except (cm.ConfigError,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as exc:
        if shutdown_done and not start_attempted:
            # Restore when there is verified absence of any device mutation.
            # A successful CLI invocation already validates device and mapping;
            # otherwise require verified absence before restoring power.
            try:
                with ExitStack() as restore:
                    restore.enter_context(lock(cm.LOCK_FILE))
                    restore.enter_context(lock(startup_apply.LOCKS[1]))
                    restore.enter_context(lock(startup_apply.LOCKS[2]))
                    check_owner()
                    if read_state(record,node)=="stopped":
                        if device_attempted and not device_call_succeeded:
                            check_no_device(record,share,node)
                        run_power(record,"start")
            except (cm.ConfigError,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError):
                pass
        if attempted:
            return "uncertain","attachment-outcome-uncertain",None
        code=str(exc) if isinstance(exc,cm.ConfigError) and str(exc) in BLOCK_REASONS else "attachment-preconditions-failed"
        return "blocked",code,None
