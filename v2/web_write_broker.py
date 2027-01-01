#!/usr/bin/env python3
"""Narrow web-write adapter. No shell or direct guest changes.
Credential provisioning is an immediate node-local guarded command, never queued.

The network-facing HTTP integration must explicitly enable this separate socket.
All queue effects remain executed by the existing independent worker.
"""
import json
import hashlib
import hmac
import stat
from contextlib import ExitStack
import os
import pwd
import socket
import subprocess
import re
from pathlib import Path
import time

import config_manager as cm
import credential_guard
import attachment_manager as am
import guest_identity as gi
import attachment_apply
import cluster_catalog as cc
import cluster_transaction as ct
import operation_queue as q
import node_api_protocol as protocol
from node_api_broker import authorized
from queue_worker import production_store
import startup_guard
import share_apply
import share_teardown
import watcher

MAX_REQUEST = 32768
SHARE_ACTIONS = frozenset(("share-register", "share-mount", "share-unmount", "share-remove"))
QUEUE_TYPES = SHARE_ACTIONS | attachment_apply.ACTIONS | {"reconcile-preview", "reconcile-apply"}
COMMANDS = {
    "catalog": set(),
    "attachment-catalog": set(),
    "resolve-guest": {"vmid"},
    "attachment-power-state": {"attachment_id", "expected_revision"},
    "guest-catalog": set(),
    "guest-agent-config": {"vmid"},
    "set-attachment-nodes": {"attachment_id", "expected_revision", "nodes"},
    "create-attachment": {"attachment_id", "share_id", "guest_type", "vmid", "subdir", "guest_path", "guest_instance"},
    "set-attachment-policy": {"attachment_id", "expected_revision", "desired_attached", "startup_enabled"},
    "prepare-attachment-action": {"attachment_id", "expected_revision", "action"},
    "create-share": {"share_id", "name", "server", "policy"},
    "set-share-modes": {"share_id", "expected_revision", "file_mode", "dir_mode"},
    "edit-share": {"share_id", "expected_revision", "name", "server"},
    "delete-share": {"share_id", "expected_revision"},
    "set-share-nodes": {"share_id", "expected_revision", "nodes"},
    "deassign-share-node": {"share_id", "expected_revision"},
    "provision-credentials": {"share_id", "expected_revision", "username", "password"},
    "credential-status": {"share_id", "expected_revision"},
    "update-credentials": {"share_id", "expected_revision", "username", "password", "update_token"},
    "set-policy": {"share_id", "expected_revision", "policy"},
    "assign-node": {"share_id", "expected_revision", "policy"},
    "prepare-action": {"share_id", "expected_revision", "action"},
    "prepare-preview": {"share_id", "expected_revision"},
    "prepare-startup-apply": {"share_id", "expected_revision", "preview_id"},
    "enqueue": {"request", "approval_digest"},
    "get-operation": {"operation_id"},
    "list-operations": set(),
}


def need(ok, code):
    cm.require(ok, code)


def validate(message):
    need(isinstance(message, dict) and isinstance(message.get("command"), str),
         "invalid-command")
    cmd = message["command"]
    need(cmd in COMMANDS and (set(message) == {"command", "node"} | COMMANDS[cmd]
         or (cmd == "create-share" and set(message)-{"nodes"} == {"command","node"} | COMMANDS[cmd])
         or (cmd == "create-share" and set(message)-{"nodes"} == {"command","node"} | COMMANDS[cmd] | cm.MODE_FIELDS)
         or (cmd == "create-attachment" and set(message)-{"guest_type","nodes"} == {"command", "node"} | (COMMANDS[cmd]-{"guest_type"}))),
         "invalid-command-fields")
    need(cm.matches(cm.NODE, message["node"]), "invalid-node")
    for key in ("share_id", "attachment_id", "operation_id", "preview_id"):
        if key in message:
            need(cm.matches(cm.ID, message[key]), "invalid-id")
    if "expected_revision" in message:
        rev = message["expected_revision"]
        need(type(rev) is int and 1 <= rev < 2**53-1, "invalid-revision")
    if "guest_instance" in message:
        need(cm.matches(gi.INSTANCE,message["guest_instance"]),"invalid-guest-instance")
    if "vmid" in message:
        need(cm.matches(am.VMID,message["vmid"]),"invalid-guest-id")
    if "nodes" in message:
        nodes=message["nodes"]
        need(isinstance(nodes,list) and 1<=len(nodes)<=256
             and all(cm.matches(cm.NODE,n) for n in nodes)
             and len(set(nodes))==len(nodes),"invalid-node-selection")
    if cm.MODE_FIELDS & set(message):
        need(cm.MODE_FIELDS <= set(message) and all(cm.matches(cm.MODE,message[k]) for k in cm.MODE_FIELDS),"invalid-share-modes")
    if "policy" in message:
        need(isinstance(message["policy"], str) and message["policy"] in cm.POLICIES,
             "invalid-policy")
    if cmd in ("provision-credentials","update-credentials"):
        if cmd == "update-credentials":
            need(cm.matches(q.SHA,message["update_token"]), "invalid-credential-token")
        for key in ("username", "password"):
            value = message[key]
            need(isinstance(value, str) and 0 < len(value) <= credential_guard.MAX_CREDENTIAL
                 and not any(ord(c) < 32 or ord(c) == 127 for c in value), "invalid-credential-format")
    if cmd == "prepare-action":
        need(isinstance(message["action"], str) and message["action"] in SHARE_ACTIONS,
             "invalid-share-action")
    if cmd == "prepare-attachment-action":
        need(isinstance(message["action"], str) and message["action"] in attachment_apply.ACTIONS,
             "invalid-attachment-action")
    if cmd == "set-attachment-policy":
        need(type(message["desired_attached"]) is bool and type(message["startup_enabled"]) is bool
             and (not message["startup_enabled"] or message["desired_attached"]), "invalid-attachment-policy")
    if cmd == "enqueue":
        req = q.validate_request(message["request"])
        need(req["operation_type"] in QUEUE_TYPES and req["scope"]["kind"] in ("share", "attachment"),
             "operation-not-allowed")
        need(cm.matches(q.SHA, message["approval_digest"]) and
             message["approval_digest"] == q.digest(req), "explicit-approval-required")
        need(req["target_node"] == message["node"], "wrong-target-node")
        need(not (req["operation_type"] == "share-mount" and req["scope"]["kind"] == "attachment"),"migration-mount-internal-only")
    return cmd


def resolve_guest(message, roster, eligible):
    item=roster.get(message["vmid"])
    need(item is not None and item[0] in eligible,"guest-not-found-or-owner-unverified")
    if "guest_type" in message:
        need(message["guest_type"]==item[1],"guest-type-mismatch")
    return {"vmid":message["vmid"],"node":item[0],"type":item[1],"guest_instance":gi.lookup(item[0],item[1],message["vmid"])}


def agent_native_json(args):
    # Fixed native API endpoints, no shell, bounded response.
    result=subprocess.run(["/usr/bin/pvesh","get",*args,"--output-format","json"],
        env=share_apply.ENV,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,timeout=5,check=True)
    return cm.strict_json(result.stdout,cm.MAX_DOCUMENT)


def guest_agent_config(node,vmid,attachments,catalog,owners,native=agent_native_json,eligible=None,metadata_only=False):
    """Owner- and instance-scoped metadata; no guest execution."""
    roster=owners()
    need(roster.get(vmid)==(node,"vm"),"agent-guest-unverified")
    instance=gi.current(node,"vm",vmid)
    eligible={node} if eligible is None else eligible
    records=attachments()
    shares=catalog()
    selected=[r for r in records if r["vmid"]==vmid and r["type"]=="vm" and r.get("guest_instance")==instance]
    need(len(selected)<=64,"agent-attachment-limit")
    # Administrative policy reads need only the verified catalog, not devices.
    tags=[]
    mappings={}
    if not metadata_only and any(item["desired_attached"] for item in selected):
        config=native(["/nodes/"+node+"/qemu/"+vmid+"/config","--current","1"])
        need(isinstance(config,dict),"agent-native-config-unverified")
        tags=[str(v).split(",",1)[0].removeprefix("dirid=")
              for k,v in config.items() if re.fullmatch(r"virtiofs[0-9]",k)]
        if any("sm"+item["id"][:12] in tags for item in selected):
            # One native call for all mappings; duplicates or malformed data
            # cannot become ready. Unavailable mappings never mean detached.
            try:
                rows=native(["/cluster/mapping/dir"])
                need(isinstance(rows,list),"agent-mapping-unverified")
                for row in rows:
                    need(isinstance(row,dict) and isinstance(row.get("id"),str)
                         and row["id"] not in mappings,"agent-mapping-unverified")
                    mappings[row["id"]]=row
            except (cm.ConfigError,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError):
                mappings={}
    by_share={r["id"]:r for r in shares}
    result=[]
    for item in selected:
        am.validate(item)
        tag="sm"+item["id"][:12]
        share=by_share.get(item["share_id"])
        state="waiting"
        if not item["desired_attached"]:
            state="detached"
        elif am.secure_guest_path(item["guest_path"],"vm") and share and am.allowed_on(item,node) and cm.effective_policy(share,node,eligible) is not None and tags.count(tag)==1:
            try:
                mapping=mappings[tag]
                maps=mapping["map"]
                need(isinstance(maps,list) and len(maps)==1,"agent-mapping-unverified")
                row=maps[0]
                if isinstance(row,str):
                    row=dict(part.split("=",1) for part in row.split(","))
                need(row["node"]==node and row["path"]==str(Path(share["mount_point"])/item["subdir"]),
                     "agent-mapping-unverified")
                # A native device pointing at an unmounted host directory is not
                # eligible even if the directory still exists.
                share_teardown.mount_safe(share,True)
                state="ready"
            except (cm.ConfigError,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError):
                state="waiting"
        result.append({"id":item["id"],"name":share["name"] if share else "share",
            "tag":tag,"guest_path":item["guest_path"] or "/mnt/share-"+item["id"],
            "device_state":state,"revision":item["revision"]})
    need(roster==owners() and records==attachments() and shares==catalog() and gi.current(node,"vm",vmid)==instance,
         "agent-catalog-changed")
    return {"vmid":vmid,"guest_instance":instance,"attachments":result}



def attachment_record(message, node, roster, eligible):
    guest=resolve_guest(message,roster,eligible)
    need(guest["node"]==node,"guest-owner-not-local")
    need(cm.matches(gi.INSTANCE,guest["guest_instance"]) and message["guest_instance"]==guest["guest_instance"],"guest-instance-marker-required-or-changed")
    placement = {"allowed_nodes":sorted(message["nodes"])} if "nodes" in message else {}
    need(am.secure_guest_path(message["guest_path"],guest["type"]),"guest-path-must-be-under-mnt")
    return am.validate({**placement,"schema_version":1,"revision":1,"id":message["attachment_id"],
        "share_id":message["share_id"],"type":guest["type"],"vmid":guest["vmid"],"guest_instance":guest["guest_instance"],
        "subdir":message["subdir"],"guest_path":message["guest_path"],
        "desired_attached":False,"startup_enabled":False})


def current(records, sid, revision):
    record = next((r for r in records if r["id"] == sid), None)
    need(record is not None, "share-not-found")
    need(record["revision"] == revision, "desired-configuration-changed")
    return record


def create_record(message, node):
    sid = message["share_id"]
    name = message["name"]
    need(cm.matches(cm.NAME, name) and name not in (".", "..") and not name.startswith("--"),
         "invalid-share-name")
    need(cm.valid_server(message["server"]), "invalid-nas-server")
    return cm.validate_share({
        "schema_version": 1, "revision": 1, "id": sid, "name": name,
        "protocol": "smb", "server": message["server"], "credential_ref": sid,
        "mount_point": "/mnt/nas/" + name + "-" + sid,
        **({k:message[k] for k in cm.MODE_FIELDS} if cm.MODE_FIELDS <= set(message) else {}),
        "distribution": "selected-nodes", "default_mount_policy": message["policy"] if "nodes" in message else "on-demand",
        "nodes": {n: {"mount_policy": message["policy"]} for n in message.get("nodes",[node])},
    })


def selected_nodes_record(record, selected, eligible):
    need(record["distribution"]=="selected-nodes","global-distribution-not-editable")
    selected=set(selected)
    # Existing assignments are retained here; removal has a dedicated local
    # decommission proof and native transaction path.
    need(set(record["nodes"]) <= selected <= set(eligible),"node-addition-only-or-membership-unverified")
    return cm.validate_share({**record,"revision":record["revision"]+1,
        "nodes":{n:record["nodes"].get(n,{"mount_policy":record["default_mount_policy"]}) for n in sorted(selected)}})


def deassign_local(message, scope, read_scope, catalog, transaction, observe, legacy_fingerprint):
    """Only the removed node may prove its own complete decommission."""
    node=scope.node
    with ExitStack() as stack:
        for path in credential_guard.LOCKS:
            stack.enter_context(cm.local_writer_lock(path))
        need(read_scope()==scope,"cluster-scope-changed")
        record=current(catalog(),message["share_id"],message["expected_revision"])
        need(record["distribution"]=="selected-nodes" and node in record["nodes"]
             and len(record["nodes"])>1,"cannot-remove-last-or-global-assignment")
        before=legacy_fingerprint()
        observation=observe()
        row=share_apply.checked_row(record,node,observe,observation,mode="clustered")
        need(row["registration"]=="absent" and row["findings"]==["missing-registration"]
             and observation["inventory_complete_for_absence"] is True,"node-not-decommissioned")
        # Reuse the conservative dependency check; no automatic detach or
        # unmount. Shared mappings and unknown owners are blocking evidence.
        local=dict(observation)
        local["attachments"]=[a for a in observation["attachments"]
            if a["observed"].get("ownership")!="remote" or a["observed"].get("owner_node") in (None,node)]
        local["attachment_catalog"]={**observation.get("attachment_catalog",{}),"definitions":[
            a for a in observation.get("attachment_catalog",{}).get("definitions",[])
            if a.get("owner_node") in (None,node)]}
        share_teardown.dependencies_clear(record,node,local)
        share_teardown.mount_safe(record,False)
        share_teardown.verify_removed(record)
        need(before==legacy_fingerprint() and read_scope()==scope,"local-decommission-evidence-changed")
        result=transaction({"command":"deassign-local-share","node":node,"share_id":record["id"],
             "expected_revision":record["revision"],"legacy_fingerprint":before})
        return {"share":public_record(result["share"])}


def policy_record(record, node, policy):
    need(cm.effective_policy(record, node, {node}) is not None, "share-not-assigned")
    return cm.validate_share({**record, "revision": record["revision"] + 1,
                              "nodes": {**record["nodes"], node: {"mount_policy": policy}}})


def provision_credentials(message, node, *, clustered=False):
    # Exact input validated by dispatch; no queue, subprocess argv or catalog publication.
    data = credential_guard.validate_secret(
        ("username=" + message["username"] + "\npassword=" + message["password"] + "\n").encode("utf-8"))
    result = credential_guard.perform(
        message["share_id"], "update" if message["command"] == "update-credentials" else "provision", data,
        **({"expected":message["update_token"]} if message["command"] == "update-credentials" else {}), clustered=clustered,
        expected_node=node, expected_revision=message["expected_revision"])
    need(result["readiness"] == "provisioned" and type(result["changed"]) is bool,
         "credential-publication-unverified")
    return {"credential": {"readiness": "provisioned", "authentication_verified": False,
                           "changed": result["changed"]}}


def credential_status(message, node, *, clustered=False):
    result = credential_guard.perform(message["share_id"],"status",clustered=clustered,
        expected_node=node,expected_revision=message["expected_revision"])
    token = result["update_token"]
    need(token is None or cm.matches(q.SHA,token),"invalid-credential-token")
    need(result["readiness"] in ("missing","invalid","unverified","provisioned"),"invalid-credential-status")
    return {"credential":{"readiness":result["readiness"],"update_token":token,
                          "authentication_verified":False}}


def edit_decommissioned_share(message, node):
    """Standalone identity edit only after complete removal, no auto teardown."""
    with ExitStack() as stack:
        for path in credential_guard.LOCKS:
            stack.enter_context(cm.local_writer_lock(path))
        need(cm.check_standalone() == node,"deployment-changed")
        records=cm.list_definitions(cm.DEFAULT_DIRECTORY)
        record=current(records,message["share_id"],message["expected_revision"])
        observed=watcher.observe()
        row=share_apply.checked_row(record,node,watcher.observe,observed)
        need(row["registration"]=="absent" and row["findings"]==["missing-registration"]
             and observed["inventory_complete_for_absence"] is True,"share-not-decommissioned")
        share_teardown.dependencies_clear(record,node,observed)
        share_teardown.mount_safe(record,False)
        share_teardown.verify_removed(record)
        # Reuse canonical endpoint/name validation; retain assignment and ID.
        candidate=create_record({**message,"policy":cm.effective_policy(record,node,{node})},node)
        candidate=cm.validate_share({**record,"name":candidate["name"],"server":candidate["server"],
              "mount_point":candidate["mount_point"],"revision":record["revision"]+1})
        share_apply.empty_mount_path(candidate["mount_point"])
        share_teardown.dependencies_clear(candidate,node,observed)
        return {"share":public_record(cm.publish_definition(cm.DEFAULT_DIRECTORY,candidate,
                   record["revision"],node,cm.check_standalone,edit_decommissioned=True))}


def verify_share_decommission(record,node,observe,mode):
    observed=observe()
    row=share_apply.checked_row(record,node,observe,observed,mode=mode)
    need(row["registration"]=="absent" and row["findings"]==["missing-registration"]
         and observed["inventory_complete_for_absence"] is True,"share-not-decommissioned")
    share_teardown.dependencies_clear(record,node,observed)
    share_teardown.mount_safe(record,False)
    share_teardown.verify_removed(record)


def delete_share_standalone(message,node,open_store):
    with ExitStack() as stack:
        for path in credential_guard.LOCKS:
            stack.enter_context(cm.local_writer_lock(path))
        def recheck():
            need(cm.check_standalone()==node,"deployment-changed")
        recheck()
        record=current(cm.list_definitions(cm.DEFAULT_DIRECTORY),message["share_id"],message["expected_revision"])
        verify_share_decommission(record,node,watcher.observe,"standalone")
        with open_store() as store:
            listing=store.list()
            need(store.node==node and not listing["errors"] and not any(
                (r["request"]["scope"].get("share_id")==record["id"] or r["request"]["scope"].get("kind")=="node") and r["state"]["status"] in ("queued","running","uncertain")
                for r in listing["operations"]),"share-operations-pending-or-uncertain")
            need(not any(r["share_id"]==record["id"] for r in store.attachments()),"desired-attachment-reference")
            deleted=cm.delete_definition_locked(cm.DEFAULT_DIRECTORY,record,recheck)
        return {"deleted_share_id":deleted}


def delete_share_cluster(message,scope,read_scope,catalog,transaction,observe,legacy_fingerprint):
    # Other selected nodes must first use the existing local deassignment proof.
    # A multi-node all-eligible share has no such proof path; refuse it.
    with ExitStack() as stack:
        for path in credential_guard.LOCKS:
            stack.enter_context(cm.local_writer_lock(path))
        need(read_scope()==scope,"cluster-scope-changed")
        record=current(catalog(),message["share_id"],message["expected_revision"])
        need(record["distribution"]=="selected-nodes" and set(record["nodes"])=={scope.node},
             "decommission-other-assigned-nodes-first")
        before=legacy_fingerprint()
        verify_share_decommission(record,scope.node,observe,"clustered")
        need(before==legacy_fingerprint() and read_scope()==scope,"local-decommission-evidence-changed")
        return {"deleted_share_id":transaction({"command":"delete-last-share","node":scope.node,
            "share_id":record["id"],"expected_revision":record["revision"],"legacy_fingerprint":before})["deleted_share_id"]}


def public_record(record):
    return {k: v for k, v in record.items() if k != "credential_ref"}


def dispatch(message, *, check_node=cm.check_standalone,
             catalog=lambda: cm.list_definitions(cm.DEFAULT_DIRECTORY),
             publish=cm.apply_standalone, open_store=production_store,
             inspect_startup=startup_guard.inspect, attachments=am.list_definitions,
             publish_attachment=am.apply, owners=am.guest_owners):
    cmd = validate(message)
    node = check_node()
    need(node == message["node"], "wrong-target-node")
    need(cmd not in ("assign-node","deassign-share-node"), "cluster-assignment-only")
    if cmd in ("provision-credentials","update-credentials"):
        return provision_credentials(message, node)
    if cmd == "credential-status":
        return credential_status(message,node)
    if cmd == "edit-share":
        return edit_decommissioned_share(message,node)
    if cmd == "delete-share":
        return delete_share_standalone(message,node,open_store)
    if cmd == "catalog":
        return {"shares": [public_record(r) for r in catalog()]}
    if cmd == "guest-agent-config":
        return guest_agent_config(node,message["vmid"],attachments,catalog,owners)
    if cmd == "attachment-power-state":
        item=current(attachments(),message["attachment_id"],message["expected_revision"])
        need(am.owner(item,owners())==node,"guest-owner-not-local")
        return {"power_state":attachment_apply.guest_state(item,node)}
    if cmd == "resolve-guest":
        return {"guest":resolve_guest(message,owners(),{node})}
    if cmd == "guest-catalog":
        return {"guests":am.guest_catalog(owners(),{node})}
    if cmd == "attachment-catalog":
        roster = owners()
        return {"attachments": [r for r in attachments() if am.owner(r, roster) == node],
                "guests": [{"vmid": vmid, "type": kind} for vmid, (owner, kind) in sorted(roster.items())
                           if owner == node]}
    if cmd == "create-attachment":
        candidate = attachment_record(message,node,owners(),{node})
        share = next((r for r in catalog() if r["id"] == candidate["share_id"]), None)
        am.check_placement(candidate,share,node,{node})
        return {"attachment": publish_attachment(candidate, 0)}
    if cmd in ("set-attachment-policy","set-attachment-nodes"):
        record = current(attachments(), message["attachment_id"], message["expected_revision"])
        need(am.owner(record, owners()) == node, "guest-owner-not-local")
        fields = ({"allowed_nodes":sorted(message["nodes"])} if cmd == "set-attachment-nodes"
                  else {"desired_attached":message["desired_attached"],"startup_enabled":message["startup_enabled"]})
        candidate = am.validate({**record, **fields, "revision":record["revision"]+1})
        if cmd == "set-attachment-nodes":
            am.check_placement(candidate,next((s for s in catalog() if s["id"]==candidate["share_id"]),None),node,{node})
        return {"attachment": publish_attachment(candidate, record["revision"])}
    if cmd == "create-share":
        need(message.get("nodes",[node])==[node],"standalone-assignment-must-be-local")
        record = create_record(message, node)
        # Creation changes desired metadata only. No provision/register/mount.
        return {"share": public_record(publish(record, 0))}
    if cmd == "set-share-nodes":
        record=current(catalog(),message["share_id"],message["expected_revision"])
        need(message["nodes"]==[node],"standalone-assignment-must-be-local")
        candidate=selected_nodes_record(record,message["nodes"],{node})
        return {"share":public_record(publish(candidate,record["revision"]))}
    if cmd == "set-share-modes":
        record=current(catalog(),message["share_id"],message["expected_revision"])
        need(cm.effective_policy(record,node,{node}) is not None,"share-not-assigned")
        return {"share":public_record(publish(cm.validate_share({**record,**{k:message[k] for k in cm.MODE_FIELDS},"revision":record["revision"]+1}),record["revision"]))}
    if cmd == "set-policy":
        record = current(catalog(), message["share_id"], message["expected_revision"])
        candidate = policy_record(record, node, message["policy"])
        return {"share": public_record(publish(candidate, record["revision"]))}
    # Startup inspection acquires its own locks; never hold the queue lock during it.
    snapshot = (inspect_startup(message["share_id"])
                if cmd == "prepare-startup-apply" else None)
    with open_store() as store:
        need(store.node == node, "deployment-changed")
        if cmd == "get-operation":
            return {"operation": store.read(message["operation_id"])}
        if cmd == "list-operations":
            listing = store.list()
            records = sorted(listing["operations"], key=lambda r: r["state"]["updated_at"], reverse=True)
            return {"operations": [{"request": {k: r["request"][k] for k in
                        ("operation_id", "operation_type", "scope", "target_node")},
                        "state": {k: r["state"][k] for k in
                        ("status", "revision", "result_code", "updated_at")}}
                        for r in records[:50]], "error_count": len(listing["errors"])}
        if cmd == "enqueue":
            req = message["request"]
            if req["scope"]["kind"] == "attachment":
                item = next((r for r in store.attachments() if r["id"] == req["scope"]["attachment_id"]), None)
                need(item is not None and am.owner(item, owners()) == node, "guest-owner-not-local")
            return {"operation": store.enqueue(message["request"], message["approval_digest"])}
        records = store.catalog()
        if cmd == "prepare-attachment-action":
            items = store.attachments()
            item = current(items, message["attachment_id"], message["expected_revision"])
            need(am.owner(item, owners()) == node, "guest-owner-not-local")
            need(am.allowed_on(item,node) or message["action"] in am.CLEANUP_ACTIONS,"guest-owner-not-allowed")
            req = q.prepare_attachment(records, items, node, message["action"], item["id"])
            return {"request": req, "approval_digest": q.digest(req)}
        record = current(records, message["share_id"], message["expected_revision"])
        need(cm.effective_policy(record, node, {node}) is not None, "share-not-assigned")
        if cmd == "prepare-action":
            req = q.prepare_action(records, node, message["action"], record["id"])
        elif cmd == "prepare-preview":
            req = q.prepare(records, node, record["id"])
        else:
            req = store.prepare_apply(message["preview_id"], snapshot)
        return {"request": req, "approval_digest": q.digest(req)}


def cluster_metadata(message, read_scope=cc.scope, catalog=lambda:cm.list_definitions(cm.DEFAULT_DIRECTORY),
                     transaction=ct.transact, attachments=am.list_definitions,
                     owners=am.guest_owners, observe=lambda:watcher.observe(inventory_timeout=30),
                     legacy_fingerprint=am.legacy_fingerprint, effects=False, inspect_startup=startup_guard.inspect):
    """Explicit cluster metadata only. Runtime effects remain gated."""
    cmd=validate(message)
    scope=read_scope()
    need(scope.mode=="clustered" and scope.node==message["node"],"cluster-target-unverified")
    if cmd=="deassign-share-node":
        need(effects,"cluster-runtime-writes-disabled")
        return deassign_local(message,scope,read_scope,catalog,transaction,observe,legacy_fingerprint)
    if cmd=="edit-share":
        raise cm.ConfigError("cluster-identity-edit-requires-multi-node-decommission-verification")
    if cmd=="delete-share":
        need(effects,"cluster-runtime-writes-disabled")
        return delete_share_cluster(message,scope,read_scope,catalog,transaction,observe,legacy_fingerprint)
    if cmd in ("provision-credentials","update-credentials","credential-status"):
        need(effects,"cluster-runtime-writes-disabled")
        if cmd=="credential-status":
            return credential_status(message,scope.node,clustered=True)
        return provision_credentials(message,scope.node,clustered=True)
    if cmd=="catalog":
        return {"shares":[public_record(r) for r in catalog()]}
    if cmd=="guest-agent-config":
        result=guest_agent_config(scope.node,message["vmid"],attachments,catalog,owners,eligible=scope.members)
        need(read_scope()==scope,"cluster-scope-changed")
        return result
    if cmd=="attachment-power-state":
        raise cm.ConfigError("guest-power-operation-unsupported")
    if cmd == "resolve-guest":
        return {"guest":resolve_guest(message,owners(),scope.members)}
    if cmd == "guest-catalog":
        return {"guests":am.guest_catalog(owners(),scope.members)}
    if cmd == "attachment-catalog":
        roster = owners()
        return {"attachments": [r for r in attachments() if am.owner(r, roster) == scope.node],
                "guests": [{"vmid": vmid, "type": kind} for vmid, (owner, kind) in sorted(roster.items())
                           if owner == scope.node]}
    if cmd in ("create-attachment", "set-attachment-policy","set-attachment-nodes"):
        if cmd == "create-attachment":
            revision = 0
            candidate = attachment_record(message,scope.node,owners(),scope.members)
        else:
            revision = message["expected_revision"]
            record = current(attachments(), message["attachment_id"], revision)
            fields = ({"allowed_nodes":sorted(message["nodes"])} if cmd == "set-attachment-nodes"
                      else {"desired_attached":message["desired_attached"],"startup_enabled":message["startup_enabled"]})
            candidate = am.validate({**record,**fields,"revision":revision+1})
        need(am.owner(candidate, owners()) == scope.node, "guest-owner-not-local")
        share = next((r for r in catalog() if r["id"] == candidate["share_id"]), None)
        if cmd != "set-attachment-policy":
            am.check_placement(candidate,share,scope.node,scope.members)
        elif candidate["desired_attached"] and not am.allowed_on(candidate,scope.node):
            need(not candidate["startup_enabled"],"guest-owner-not-allowed")
        # Full observation stays outside the bounded native lock. Compare the
        # shared legacy record digest before/after observing and inside publish.
        before = legacy_fingerprint()
        am.validate_legacy_identity(candidate, observe(), scope.node, scope.mode)
        need(before == legacy_fingerprint() and read_scope() == scope, "legacy-attachment-or-scope-changed")
        result = transaction({"command":"publish-attachment","node":scope.node,"candidate":candidate,
                              "expected_revision":revision,"legacy_fingerprint":before})
        return {"attachment":result["attachment"]}
    if cmd in ("prepare-action","prepare-attachment-action","prepare-startup-apply"):
        need(effects,"cluster-runtime-writes-disabled")
        records=catalog()
        if cmd=="prepare-attachment-action":
            items=attachments()
            item=current(items,message["attachment_id"],message["expected_revision"])
            need(am.owner(item,owners())==scope.node and message["action"] in ct.EFFECTS,"guest-owner-not-local-or-action-disabled")
            record=next((r for r in records if r["id"]==item["share_id"]),None)
            need(record is not None and cm.effective_policy(record,scope.node,scope.members) is not None,"share-not-assigned")
            need(am.allowed_on(item,scope.node) or message["action"] in am.CLEANUP_ACTIONS,"guest-owner-not-allowed")
            req=q.prepare_attachment(records,items,scope.node,message["action"],item["id"])
        else:
            record=current(records,message["share_id"],message["expected_revision"])
            need(cm.effective_policy(record,scope.node,scope.members) is not None,"share-not-assigned")
            if cmd=="prepare-startup-apply":
                def check_node():
                    need(read_scope()==scope,"cluster-scope-changed")
                    return scope.node
                snapshot=inspect_startup(record["id"],mode="clustered",check_node=check_node,
                                         observe=lambda:watcher.observe(inventory_timeout=15))
                result=transaction({"command":"queue-prepare-apply","node":scope.node,
                                    "preview_id":message["preview_id"],"snapshot":snapshot})
                return {"request":result["request"],"approval_digest":result["approval_digest"]}
            req=q.prepare_action(records,scope.node,message["action"],record["id"])
        return {"request":req,"approval_digest":q.digest(req)}
    if cmd=="prepare-preview":
        records=catalog()
        record=current(records,message["share_id"],message["expected_revision"])
        need(cm.effective_policy(record,scope.node,scope.members) is not None,"share-not-assigned")
        req=q.prepare(records,scope.node,record["id"])
        return {"request":req,"approval_digest":q.digest(req)}
    if cmd=="enqueue":
        req=message["request"]
        is_effect=req["operation_type"] in ct.EFFECTS
        need(req["operation_type"]=="reconcile-preview" or (effects and is_effect),"cluster-runtime-writes-disabled")
        result=transaction({"command":"queue-enqueue-"+("effect" if is_effect else "preview"),"node":scope.node,
                            "request":req,"approval_digest":message["approval_digest"]})
        return {"operation":result["operation"]}
    if cmd=="get-operation":
        result=transaction({"command":"queue-get","node":scope.node,"operation_id":message["operation_id"]})
        return {"operation":result["operation"]}
    if cmd=="list-operations":
        result=transaction({"command":"queue-list","node":scope.node})
        return {"operations":[{"request":{k:r[k] for k in ("operation_id","operation_type","scope")},
                               "state":{k:r["state"][k] for k in ("status","revision","result_code","updated_at")}} for r in result["operations"][:50]],
                "error_count":len(result["errors"])}
    if cmd=="create-share":
        need(set(message.get("nodes",[scope.node]))<=scope.members,"node-selection-not-in-membership")
        candidate=create_record(message,scope.node)
        revision=0
    elif cmd in ("set-policy","assign-node","set-share-nodes","set-share-modes"):
        record=current(catalog(),message["share_id"],message["expected_revision"])
        if cmd=="set-share-modes":
            candidate=cm.validate_share({**record,**{k:message[k] for k in cm.MODE_FIELDS},"revision":record["revision"]+1})
        elif cmd=="set-share-nodes":
            candidate=selected_nodes_record(record,message["nodes"],scope.members)
        elif cmd=="assign-node":
            need(record["distribution"]=="selected-nodes" and scope.node not in record["nodes"],
                 "already-assigned-or-global")
            candidate=cm.validate_share({**record,"revision":record["revision"]+1,
                         "nodes":{**record["nodes"],scope.node:{"mount_policy":message["policy"]}}})
        else:
            candidate=policy_record(record,scope.node,message["policy"])
        revision=record["revision"]
    else:
        raise cm.ConfigError("cluster-runtime-writes-disabled")
    result=transaction({"command":"publish-share","node":scope.node,"candidate":candidate,"expected_revision":revision})
    return {"share":public_record(result["share"])}


APPROVAL_KEY = Path("/etc/pveshare-api/queue-approval.key")
APPROVAL_WINDOW = 300


def approval_key():
    # Dedicated root-only key, independent of the transport token and TLS key.
    fd = os.open(APPROVAL_KEY, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        need(stat.S_ISREG(st.st_mode) and st.st_uid == 0 and
             stat.S_IMODE(st.st_mode) == 0o600 and st.st_nlink == 1 and
             st.st_size == 32, "unsafe-queue-approval-key")
        key = f.read(33)
        need(len(key) == 32, "invalid-queue-approval-key")
        return key


def approval_mac(key, request, window):
    payload = ("pveshare-web-approval-v1:" + str(window) + ":" + q.digest(request)).encode("ascii")
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


def production_dispatch(message):
    # Bind browser preparation to the root broker without changing the
    # persisted queue format or the local root CLI/worker digest contract.
    if not isinstance(message, dict):
        raise cm.ConfigError("invalid-command")
    cmd = message.get("command")
    preparing = isinstance(cmd, str) and cmd in (
        "prepare-action", "prepare-attachment-action", "prepare-preview", "prepare-startup-apply")
    if cmd == "enqueue":
        req = q.validate_request(message.get("request"))
        supplied = message.get("approval_digest")
        need(cm.matches(q.SHA, supplied), "explicit-approval-required")
        key = approval_key()
        window = int(time.time()) // APPROVAL_WINDOW
        need(any(hmac.compare_digest(supplied, approval_mac(key, req, w))
                 for w in (window, window - 1)), "explicit-approval-required")
        message = {**message, "approval_digest": q.digest(req)}
    elif preparing:
        key = approval_key()
    # This gate must be deliberately enabled on a reviewed cluster installation.
    if os.environ.get("PVESHARE_CLUSTER_CATALOG")=="1" and cc.scope().mode=="clustered":
        result = cluster_metadata(message,effects=os.environ.get("PVESHARE_CLUSTER_EFFECTS")=="1")
    else:
        result = dispatch(message)
    if preparing:
        req = result["request"]
        result = {**result, "approval_digest": approval_mac(key, req, int(time.time()) // APPROVAL_WINDOW)}
    return result


GUEST_READ_COMMANDS = frozenset(("resolve-guest", "guest-agent-config", "guest-agent-catalog"))


def production_guest_read(message):
    """Dedicated read-only broker; never calls the mutation dispatcher."""
    need(isinstance(message,dict) and set(message)=={"command","node","vmid"}
         and isinstance(message["command"],str) and message["command"] in GUEST_READ_COMMANDS
         and cm.matches(cm.NODE,message["node"]) and cm.matches(am.VMID,message["vmid"]),
         "invalid-guest-read")
    scope=cc.scope()
    need(scope.node==message["node"],"wrong-target-node")
    if message["command"]=="resolve-guest":
        roster=am.guest_owners()
        guest=resolve_guest(message,roster,scope.members)
        need(roster==am.guest_owners() and gi.lookup(guest["node"],guest["type"],guest["vmid"])==guest["guest_instance"],
             "guest-identity-changed")
        result={"guest":guest}
    else:
        result=guest_agent_config(scope.node,message["vmid"],am.list_definitions,
            lambda:cm.list_definitions(cm.DEFAULT_DIRECTORY),am.guest_owners,
            eligible=scope.members,metadata_only=message["command"]=="guest-agent-catalog")
    need(cc.scope()==scope,"guest-scope-changed")
    return result


def read_message(conn, maximum=MAX_REQUEST):
    deadline = time.monotonic() + 2
    raw = bytearray()
    while True:
        remaining = deadline-time.monotonic()
        need(remaining > 0, "request-timeout")
        conn.settimeout(remaining)
        part = conn.recv(min(4096, maximum+1-len(raw)))
        if not part:
            return cm.strict_json(bytes(raw), maximum)
        raw.extend(part)
        need(len(raw) <= maximum, "request-too-large")


def handle(conn, uid, run=production_dispatch):
    if not authorized(conn, uid):
        return
    message = None
    try:
        message = read_message(conn,512) if run is production_guest_read else read_message(conn)
        result = {"ok": True, "schema_version": 1, **run(message)}
    except cm.ConfigError as exc:
        # Only fixed, non-secret deletion reason codes are exposed.
        deletion_reasons = {"share-not-decommissioned", "managed-attachment-reference",
            "desired-attachment-reference", "pve-path-reference", "mount-still-present",
            "removal-artifacts-remain", "removal-unit-remains", "share-operations-pending-or-uncertain",
            "decommission-other-assigned-nodes-first", "inventory-not-verified", "share-not-verified"}
        code = str(exc)
        result = {"ok": False, "schema_version": 1, "error": code if isinstance(message,dict)
                  and message.get("command")=="delete-share" and code in deletion_reasons
                  else "request-rejected-or-conflict"}
    except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError, subprocess.SubprocessError):
        result = {"ok": False, "schema_version": 1, "error": "write-broker-unavailable"}
    try:
        conn.settimeout(5)
        conn.sendall(protocol.encode(result))
    except (OSError, ValueError, TypeError, RecursionError, OverflowError):
        return


def main():
    import sys
    if os.geteuid() != 0 or sys.argv[1:] not in ([], ["--guest-read-only"]):
        return 1
    uid = pwd.getpwnam("pveshare-api").pw_uid
    if uid == 0:
        return 1
    with socket.socket(fileno=0) as conn:
        handle(conn, uid, run=production_guest_read if sys.argv[1:] else production_dispatch)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
