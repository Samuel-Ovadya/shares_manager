import contextlib
import json
import os
import socket
import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
import config_manager as cm
import operation_queue as q
import web_write_broker as w

SID = "a" * 32
NODE = "testnode"

class GuestAgentConfigTest(unittest.TestCase):
    def test_owner_and_current_mapping_only(self):
        from test_attachment_manager import definition
        from test_watcher import desired, NODE, AID
        item=definition(desired_attached=True,guest_instance="e"*64)
        share=desired()
        tag="sm"+AID[:12]
        native=Mock(side_effect=[{"virtiofs0":"dirid="+tag+",cache=auto"},
            [{"id":tag,"map":[{"node":NODE,"path":share["mount_point"]}]}]])
        with patch.object(w.share_teardown,"mount_safe"),patch.object(w.gi,"current",return_value="e"*64):
            result=w.guest_agent_config(NODE,"102",lambda:[item],lambda:[share],lambda:{"102":(NODE,"vm")},native)
        self.assertEqual(result["attachments"][0]["device_state"],"ready")
        self.assertEqual(native.call_count,2)
        self.assertNotIn("server",result["attachments"][0])
        with self.assertRaises(cm.ConfigError):
            w.guest_agent_config(NODE,"103",lambda:[item],lambda:[share],lambda:{"102":(NODE,"vm")},native)
    def test_pending_or_absent_device_is_waiting(self):
        from test_attachment_manager import definition
        from test_watcher import desired, NODE
        item=definition(desired_attached=True,guest_instance="e"*64)
        with patch.object(w.gi,"current",return_value="e"*64):
            result=w.guest_agent_config(NODE,"102",lambda:[item],lambda:[desired()],lambda:{"102":(NODE,"vm")},Mock(return_value={}))
        self.assertEqual(result["attachments"][0]["device_state"],"waiting")

    def test_mapping_batch_constant_calls_and_duplicate_fails_closed(self):
        from test_attachment_manager import definition
        from test_watcher import desired, NODE, AID, OTHER
        instance="e"*64
        records=[definition(guest_instance=instance),definition(id=OTHER,guest_instance=instance,subdir="sub")]
        share=desired()
        tags=["sm"+r["id"][:12] for r in records]
        config={f"virtiofs{i}":tag for i,tag in enumerate(tags)}
        mappings=[{"id":tag,"map":[{"node":NODE,"path":str(Path(share["mount_point"])/r["subdir"])}]}
                  for tag,r in zip(tags,records)]
        with patch.object(w.gi,"current",return_value=instance),patch.object(w.share_teardown,"mount_safe"):
            for rows,expected in ((mappings,["ready","ready"]),(mappings+[mappings[0]],["waiting","waiting"])):
                native=Mock(side_effect=[config,rows])
                result=w.guest_agent_config(NODE,"102",lambda:records,lambda:[share],lambda:{"102":(NODE,"vm")},native)
                self.assertEqual([r["device_state"] for r in result["attachments"]],expected)
                self.assertEqual(native.call_count,2)

    def test_metadata_only_and_mutation_rejected(self):
        from test_attachment_manager import definition
        from test_watcher import desired, NODE
        native=Mock(side_effect=AssertionError("native API must not run"))
        with patch.object(w.gi,"current",return_value="e"*64):
            result=w.guest_agent_config(NODE,"102",lambda:[definition(guest_instance="e"*64)],
                lambda:[desired()],lambda:{"102":(NODE,"vm")},native,metadata_only=True)
        self.assertEqual(result["attachments"][0]["device_state"],"waiting")
        native.assert_not_called()
        with self.assertRaises(cm.ConfigError):
            w.production_guest_read({"command":"create-share","node":NODE,"vmid":"102"})

    def test_cluster_shared_desired_catalog_follows_owner_and_reads_latest_revision(self):
        from test_attachment_manager import definition
        from test_watcher import desired, AID
        import attachment_manager as am
        import cluster_catalog as cc
        # Both simulated nodes read the same catalog files, not a WebApp copy.
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            shares=root/"shares";shares.mkdir()
            attachments=root/"attachment-definitions";attachments.mkdir()
            record=definition(allowed_nodes=["a","b"])
            share=desired(nodes={"a":{"mount_policy":"always"},"b":{"mount_policy":"always"}})
            (shares/(share["id"]+".json")).write_text(json.dumps(share))
            path=attachments/(AID+".json")
            path.write_text(json.dumps(record))
            owners={"102":("a","vm")}
            catalog=am.list_definitions
            with patch.object(w.am,"list_definitions",side_effect=lambda:catalog(attachments)), \
                 patch.object(cm,"DEFAULT_DIRECTORY",shares), \
                 patch.object(w.am,"guest_owners",side_effect=lambda:dict(owners)), \
                 patch.object(w.gi,"current",return_value="e"*64), \
                 patch.object(w.gi,"lookup",return_value="e"*64):
                def read(node,command):
                    with patch.object(w.cc,"scope",return_value=cc.Scope(node,"clustered",frozenset({"a","b"}))):
                        return w.production_guest_read({"command":command,"node":node,"vmid":"102"})
                self.assertEqual(read("a","guest-agent-catalog")["attachments"][0]["revision"],1)
                owners["102"]=("b","vm")
                self.assertEqual(read("a","resolve-guest")["guest"]["node"],"b")
                with self.assertRaisesRegex(cm.ConfigError,"agent-guest-unverified"):
                    read("a","guest-agent-catalog")
                path.write_text(json.dumps({**record,"revision":2,"desired_attached":False}))
                latest=read("b","guest-agent-catalog")["attachments"][0]
                self.assertEqual((latest["revision"],latest["device_state"]),(2,"detached"))
                with patch.object(w.cc,"scope",side_effect=cm.ConfigError("cluster-quorum-unavailable")):
                    with self.assertRaisesRegex(cm.ConfigError,"cluster-quorum-unavailable"):
                        w.production_guest_read({"command":"guest-agent-catalog","node":"b","vmid":"102"})


class BrokerTest(unittest.TestCase):
    def setUp(self):
        identity = patch.object(w.gi, "lookup", return_value="e"*64)
        identity.start()
        self.addCleanup(identity.stop)
        self.create = dict(command="create-share", node=NODE, share_id=SID,
                           name="example", server="nas.example.test", policy="on-demand")
        self.record = w.create_record(self.create, NODE)
        self.publish = Mock(side_effect=lambda r, rev: r)
        self.store = Mock(node=NODE)
        self.store.catalog.return_value = [self.record]
        self.store.enqueue.side_effect = lambda req, digest: {"request": req, "state": {"status": "queued"}}
        self.open_store = lambda: contextlib.nullcontext(self.store)

    def call(self, message, **kwargs):
        return w.dispatch(message, check_node=lambda: NODE, catalog=lambda: [self.record],
                          publish=self.publish, open_store=self.open_store, **kwargs)

    def test_create_metadata_only(self):
        d = self.call(self.create)
        self.assertNotIn("credential_ref", d["share"])
        self.assertEqual(d["share"]["mount_point"], "/mnt/nas/example-"+SID)
        self.publish.assert_called_once_with(self.record, 0)
        self.store.enqueue.assert_not_called()

    def test_standalone_checklist_local_only(self):
        msg={**self.create,"nodes":[NODE],"policy":"always"}
        result=self.call(msg)
        self.assertEqual(result["share"]["nodes"],{NODE:{"mount_policy":"always"}})
        self.assertEqual(result["share"]["default_mount_policy"],"always")
        for nodes in ([],[NODE,NODE],[NODE,"other"],["other"],"testnode",[{}]):
            with self.assertRaises(cm.ConfigError):
                self.call({**msg,"nodes":nodes})
        self.assertEqual(self.publish.call_count,1)
        self.store.enqueue.assert_not_called()

    def test_cluster_create_checklist_and_additions_preserve_existing_policy(self):
        scope=Mock(mode="clustered",node=NODE,members=frozenset({NODE,"pve2","pve3"}))
        txn=Mock(side_effect=lambda m:{"share":m["candidate"]})
        msg={**self.create,"nodes":[NODE,"pve2"],"policy":"always"}
        out=w.cluster_metadata(msg,read_scope=lambda:scope,transaction=txn)
        self.assertEqual(out["share"]["nodes"],{NODE:{"mount_policy":"always"},"pve2":{"mount_policy":"always"}})
        record=txn.call_args.args[0]["candidate"]
        record["nodes"]["pve2"]["mount_policy"]="manual"
        edit=dict(command="set-share-nodes",node=NODE,share_id=SID,expected_revision=1,nodes=[NODE,"pve2","pve3"])
        out=w.cluster_metadata(edit,read_scope=lambda:scope,catalog=lambda:[record],transaction=txn)
        self.assertEqual(out["share"]["nodes"],{NODE:{"mount_policy":"always"},"pve2":{"mount_policy":"manual"},"pve3":{"mount_policy":"always"}})
        for nodes in ([NODE], [NODE,"pve2","unknown"]):
            with self.assertRaises(cm.ConfigError):
                w.cluster_metadata({**edit,"nodes":nodes},read_scope=lambda:scope,catalog=lambda:[record],transaction=txn)
        with self.assertRaises(cm.ConfigError):
            w.cluster_metadata({**msg,"nodes":["unknown"]},read_scope=lambda:scope,transaction=txn)
        self.assertEqual(txn.call_count,2)

    def test_deassign_local_requires_absence_and_credential_cleanup(self):
        scope=Mock(mode="clustered",node=NODE,members=frozenset({NODE,"pve2"}))
        record={**self.record,"nodes":{NODE:{"mount_policy":"on-demand"},"pve2":{"mount_policy":"always"}}}
        obs={"inventory_complete_for_absence":True,"attachments":[],"attachment_catalog":{"definitions":[]}}
        txn=Mock(return_value={"share":{**record,"revision":2,"nodes":{"pve2":{"mount_policy":"always"}}}})
        msg=dict(command="deassign-share-node",node=NODE,share_id=SID,expected_revision=1)
        kwargs=dict(read_scope=lambda:scope,catalog=lambda:[record],transaction=txn,observe=lambda:obs,
                    legacy_fingerprint=lambda:"a"*64,effects=True)
        with patch.object(cm,"local_writer_lock",side_effect=lambda _:contextlib.nullcontext()), \
             patch.object(w.share_apply,"checked_row",return_value={"registration":"present"}) as row, \
             patch.object(w.share_teardown,"dependencies_clear"),patch.object(w.share_teardown,"mount_safe"), \
             patch.object(w.share_teardown,"verify_removed") as removed:
            with self.assertRaises(cm.ConfigError):
                w.cluster_metadata(msg,**kwargs)
            txn.assert_not_called()
            row.return_value={"registration":"absent","findings":["missing-registration"]}
            removed.side_effect=cm.ConfigError("credentials-remain")
            with self.assertRaises(cm.ConfigError):
                w.cluster_metadata(msg,**kwargs)
            txn.assert_not_called()
            removed.side_effect=None
            out=w.cluster_metadata(msg,**kwargs)
            self.assertEqual(set(out["share"]["nodes"]),{"pve2"})
            txn.assert_called_once_with({"command":"deassign-local-share","node":NODE,"share_id":SID,
                "expected_revision":1,"legacy_fingerprint":"a"*64})

    def test_reject_creds_paths_and_other_node(self):
        for patch in ({"password":"not-allowed"}, {"mount_point":"/etc"}, {"node":"other"}, {"server":"http://x"}):
            with self.assertRaises(cm.ConfigError):
                self.call({**self.create, **patch})
        self.publish.assert_not_called()

    def credential_message(self):
        return dict(command="provision-credentials", node=NODE, share_id=SID,
                    expected_revision=1, username="test-user", password="test-secret=123")

    def test_provision_direct_and_redacted(self):
        self.open_store = Mock(side_effect=AssertionError("must not open queue"))
        with patch.object(w.credential_guard, "perform", return_value={
                "readiness":"provisioned", "changed":True, "private":"test-secret=123"}) as guard:
            result = self.call(self.credential_message())
        guard.assert_called_once_with(SID, "provision", b"username=test-user\npassword=test-secret=123\n",
                                      clustered=False, expected_node=NODE, expected_revision=1)
        self.assertEqual(result, {"credential":{"readiness":"provisioned",
                         "authentication_verified":False,"changed":True}})
        self.open_store.assert_not_called()
        self.publish.assert_not_called()

    def test_provision_rejects_invalid_input_and_wrong_target(self):
        message = self.credential_message()
        with patch.object(w.credential_guard, "perform") as guard:
            for changes in ({"node":"other"}, {"expected_revision":0}, {"username":""},
                            {"password":"bad\nusername=injected"}, {"password":"bad\x00"},
                            {"password":"é"*4096}, {"password":False}, {"path":"/etc"}):
                with self.subTest(changes=list(changes)):
                    with self.assertRaises(cm.ConfigError):
                        self.call({**message, **changes})
            with self.assertRaises(cm.ConfigError):
                self.call({k:v for k,v in message.items() if k!="password"})
        guard.assert_not_called()

    def test_provision_cluster_effect_gate(self):
        scope = Mock(mode="clustered", node=NODE)
        transaction = Mock()
        with patch.object(w.credential_guard, "perform", return_value={
                "readiness":"provisioned","changed":True}) as guard:
            with self.assertRaises(cm.ConfigError):
                w.cluster_metadata(self.credential_message(), read_scope=lambda:scope, transaction=transaction)
            guard.assert_not_called()
            w.cluster_metadata(self.credential_message(), read_scope=lambda:scope,
                               transaction=transaction, effects=True)
            self.assertTrue(guard.call_args.kwargs["clustered"])
        transaction.assert_not_called()

    def test_guard_checks_revision_and_local_absence_before_provision(self):
        guard = w.credential_guard
        data = b"username=test-user\npassword=test-secret=123\n"
        evidence = {"node":NODE,"mode":"standalone","warning_count":0,
                    "inventory_complete_for_absence":True,"shares":[
                    {"id":SID,"assignment":"assigned","registration":"absent",
                     "findings":["missing-registration"]}]}
        with patch.object(guard.os,"geteuid",return_value=0), \
             patch.object(cm,"check_standalone",return_value=NODE), \
             patch.object(cm,"local_writer_lock",side_effect=lambda _:contextlib.nullcontext()), \
             patch.object(guard,"assigned_record",return_value=self.record), \
             patch.object(w.watcher,"observe",return_value=evidence) as observe, \
             patch.object(guard,"bind",return_value=True) as bind:
            with self.assertRaises(cm.ConfigError):
                guard.perform(SID,"provision",data,expected_node="other",expected_revision=1)
            with self.assertRaises(cm.ConfigError):
                guard.perform(SID,"provision",data,expected_node=NODE,expected_revision=2)
            observe.assert_not_called()
            bind.assert_not_called()
            evidence["inventory_complete_for_absence"]=False
            with self.assertRaises(cm.ConfigError):
                guard.perform(SID,"provision",data,expected_node=NODE,expected_revision=1)
            bind.assert_not_called()
            evidence["inventory_complete_for_absence"]=True
            evidence["shares"][0]["registration"]="present"
            with self.assertRaises(cm.ConfigError):
                guard.perform(SID,"provision",data,expected_node=NODE,expected_revision=1)
            bind.assert_not_called()
            evidence["shares"][0]["registration"]="absent"
            self.assertEqual(guard.perform(SID,"provision",data,expected_node=NODE,expected_revision=1)["readiness"],"provisioned")
            bind.assert_called_once_with(self.record,NODE,"provision",data)

    def test_actual_credential_file_permissions_and_no_overwrite(self):
        guard = w.credential_guard
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)/"local-credentials"
            data = b"username=test-user\npassword=test-secret=123\n"
            self.assertTrue(guard.bind(self.record,NODE,"provision",data,base))
            cred, manifest = guard.paths(self.record,base)
            self.assertEqual(cred.read_bytes(),data)
            self.assertEqual(cred.stat().st_mode & 0o777,0o600)
            self.assertEqual(manifest.stat().st_mode & 0o777,0o600)
            self.assertNotIn(b"test-secret",manifest.read_bytes())
            self.assertEqual(guard.readiness(self.record,NODE,base),"provisioned")
            with self.assertRaises(cm.ConfigError):
                guard.bind(self.record,NODE,"provision",b"username=other\npassword=other\n",base)
            self.assertEqual(cred.read_bytes(),data)

    def test_rotation_token_and_redaction(self):
        msg={**self.credential_message(),"command":"update-credentials","update_token":"b"*64}
        with patch.object(w.credential_guard,"perform",return_value={"readiness":"provisioned","changed":True}) as guard:
            out=self.call(msg)
            guard.assert_called_once_with(SID,"update",b"username=test-user\npassword=test-secret=123\n",
                expected="b"*64,clustered=False,expected_node=NODE,expected_revision=1)
            self.assertNotIn("test-secret",json.dumps(out))
        with self.assertRaises(cm.ConfigError):
            self.call({**msg,"update_token":"wrong"})
        self.store.enqueue.assert_not_called()
        with patch.object(w.credential_guard,"perform",return_value={"readiness":"provisioned","update_token":"c"*64,
                "password":"ignored"}) as guard:
            result=self.call(dict(command="credential-status",node=NODE,share_id=SID,expected_revision=1))
            self.assertEqual(result["credential"]["update_token"],"c"*64)
            self.assertNotIn("password",result["credential"])

    def test_actual_rotation_rejects_stale_token(self):
        guard=w.credential_guard
        with tempfile.TemporaryDirectory() as temp:
            base=Path(temp)/"local"
            old=b"username=test-user\npassword=old\n"
            new=b"username=test-user\npassword=new\n"
            guard.bind(self.record,NODE,"provision",old,base)
            token=guard.update_token(self.record,NODE,base)
            guard.update(self.record,NODE,new,token,base)
            with self.assertRaises(cm.ConfigError):
                guard.update(self.record,NODE,old,token,base)
            cred,manifest=guard.paths(self.record,base)
            self.assertEqual(cred.read_bytes(),new)
            self.assertNotIn(new,manifest.read_bytes())
            self.assertEqual(cred.stat().st_mode & 0o777,0o600)

    def test_identity_edit_refused_on_cluster(self):
        message=dict(command="edit-share",node=NODE,share_id=SID,expected_revision=1,name="new",server="nas.invalid")
        with self.assertRaises(cm.ConfigError):
            w.cluster_metadata(message,read_scope=lambda:Mock(mode="clustered",node=NODE),effects=True)

    def test_identity_edit_decommission_guard(self):
        message=dict(command="edit-share",node=NODE,share_id=SID,expected_revision=1,name="new",server="nas.invalid")
        obs={"inventory_complete_for_absence":True}
        with patch.object(cm,"check_standalone",return_value=NODE), \
             patch.object(cm,"local_writer_lock",side_effect=lambda _:contextlib.nullcontext()), \
             patch.object(cm,"list_definitions",return_value=[self.record]), \
             patch.object(w.watcher,"observe",return_value=obs), \
             patch.object(w.share_apply,"checked_row",return_value={"registration":"present"}) as row, \
             patch.object(w.share_teardown,"dependencies_clear") as deps, \
             patch.object(w.share_teardown,"mount_safe"), \
             patch.object(w.share_teardown,"verify_removed") as removed, \
             patch.object(w.share_apply,"empty_mount_path"), \
             patch.object(cm,"publish_definition",side_effect=lambda directory,candidate,*args,**kw:candidate) as pub:
            with self.assertRaises(cm.ConfigError):
                self.call(message)
            pub.assert_not_called()
            row.return_value={"registration":"absent","findings":["missing-registration"]}
            removed.side_effect=cm.ConfigError("credential-remains")
            with self.assertRaises(cm.ConfigError):
                self.call(message)
            pub.assert_not_called()
            removed.side_effect=None
            out=self.call(message)
            self.assertEqual(out["share"]["name"],"new")
            self.assertEqual(out["share"]["id"],SID)
            self.assertEqual(out["share"]["revision"],2)
            self.assertTrue(pub.call_args.kwargs["edit_decommissioned"])
            self.assertGreaterEqual(deps.call_count,2)

    def test_delete_share_requires_verified_decommission_and_no_dependencies(self):
        message=dict(command="delete-share",node=NODE,share_id=SID,expected_revision=1)
        self.store.list.return_value={"errors":[],"operations":[]}
        self.store.attachments.return_value=[]
        with patch.object(cm,"check_standalone",return_value=NODE), \
             patch.object(cm,"local_writer_lock",side_effect=lambda _:contextlib.nullcontext()), \
             patch.object(cm,"list_definitions",return_value=[self.record]), \
             patch.object(w.watcher,"observe",return_value={"inventory_complete_for_absence":True}), \
             patch.object(w.share_apply,"checked_row",return_value={"registration":"present"}) as row, \
             patch.object(w.share_teardown,"dependencies_clear"), \
             patch.object(w.share_teardown,"mount_safe"), \
             patch.object(w.share_teardown,"verify_removed") as removed, \
             patch.object(cm,"delete_definition_locked",return_value=SID) as delete:
            with self.assertRaises(cm.ConfigError):
                self.call(message)
            row.return_value={"registration":"absent","findings":["missing-registration"]}
            removed.side_effect=cm.ConfigError("credential-remains")
            with self.assertRaises(cm.ConfigError):
                self.call(message)
            removed.side_effect=None
            self.store.list.return_value["operations"]=[{"request":{"scope":{"share_id":SID}},"state":{"status":"uncertain"}}]
            with self.assertRaises(cm.ConfigError):
                self.call(message)
            self.store.list.return_value["operations"]=[]
            self.store.attachments.return_value=[{"share_id":SID}]
            with self.assertRaises(cm.ConfigError):
                self.call(message)
            delete.assert_not_called()
            self.store.attachments.return_value=[]
            self.assertEqual(self.call(message),{"deleted_share_id":SID})
            delete.assert_called_once()

    def test_credential_failure_response_never_echoes_secret(self):
        left,right=socket.socketpair()
        with left,right:
            left.sendall(json.dumps(self.credential_message()).encode())
            left.shutdown(socket.SHUT_WR)
            w.handle(right,os.getuid(),Mock(side_effect=cm.ConfigError("test-secret=123")))
            right.shutdown(socket.SHUT_WR)
            result=left.recv(4096)
            self.assertNotIn(b"test-secret",result)
            self.assertEqual(json.loads(result)["error"],"request-rejected-or-conflict")

    def test_policy_cas_and_no_runtime_operation(self):
        cmd=dict(command="set-policy",node=NODE,share_id=SID,expected_revision=1,policy="always")
        d=self.call(cmd)
        self.assertEqual(d["share"]["revision"],2)
        self.assertEqual(d["share"]["nodes"][NODE]["mount_policy"],"always")
        self.publish.assert_called_once()
        self.store.enqueue.assert_not_called()
        with self.assertRaises(cm.ConfigError):
            self.call({**cmd,"expected_revision":2})

    def test_prepare_and_explicit_enqueue(self):
        d=self.call(dict(command="prepare-action",node=NODE,share_id=SID,expected_revision=1,action="share-mount"))
        self.store.enqueue.assert_not_called()
        msg=dict(command="enqueue",node=NODE,request=d["request"],approval_digest=d["approval_digest"])
        self.assertEqual(self.call(msg)["operation"]["state"]["status"],"queued")
        self.store.enqueue.assert_called_once_with(d["request"],d["approval_digest"])
        with self.assertRaises(cm.ConfigError):
            self.call({**msg,"approval_digest":"0"*64})

    def test_reject_invalid_actions_and_stale_revision(self):
        for action in ("attachment-attach","exec"):
            with self.assertRaises(cm.ConfigError):
                self.call(dict(command="prepare-action",node=NODE,share_id=SID,expected_revision=1,action=action))
        with self.assertRaises(cm.ConfigError):
            self.call(dict(command="prepare-action",node=NODE,share_id=SID,expected_revision=2,action="share-mount"))
        self.store.enqueue.assert_not_called()
        req=q.prepare_action([self.record],NODE,"share-remove",SID)
        with self.assertRaises(cm.ConfigError):
            self.call(dict(command="enqueue",node=NODE,request=req,approval_digest="0"*64))
        self.store.enqueue.assert_not_called()
        self.assertEqual(self.call(dict(command="enqueue",node=NODE,request=req,approval_digest=q.digest(req)))["operation"]["state"]["status"],"queued")

    def test_prepare_startup_without_apply(self):
        snap={"fake":"test"}
        self.store.prepare_apply.return_value={"test":"prepared"}
        d=self.call(dict(command="prepare-startup-apply",node=NODE,share_id=SID,expected_revision=1,preview_id="b"*32),inspect_startup=lambda sid:snap)
        self.assertEqual(d["request"],{"test":"prepared"})
        self.store.prepare_apply.assert_called_once_with("b"*32,snap)
        self.store.enqueue.assert_not_called()

    def test_real_queue_storage_dedup_and_cas(self):
        with tempfile.TemporaryDirectory() as temp:
            records = [self.record]
            store = q.Store(Path(temp)/"share-manager"/"operations",NODE,lambda:NODE,lambda:records)
            self.open_store = lambda:contextlib.nullcontext(store)
            prepared = self.call(dict(command="prepare-action",node=NODE,share_id=SID,expected_revision=1,action="share-mount"))
            self.assertFalse(store.root.exists())
            msg=dict(command="enqueue",node=NODE,request=prepared["request"],approval_digest=prepared["approval_digest"])
            first=self.call(msg)["operation"]
            self.assertEqual(first["state"]["status"],"queued")
            self.assertTrue(self.call(msg)["operation"]["deduplicated"])
            self.assertEqual(len(store.list()["operations"]),1)
            self.assertEqual(self.call(dict(command="get-operation",node=NODE,operation_id=first["request"]["operation_id"]))["operation"],store.read(first["request"]["operation_id"]))

    def test_attachment_definition_policy_and_queue(self):
        aid = "b"*32
        records = []
        def save(record, revision):
            self.assertEqual(revision, records[0]["revision"] if records else 0)
            records[:] = [record]
            return record
        self.store.attachments.side_effect = lambda: records
        kwargs = dict(attachments=lambda: records, publish_attachment=save, owners=lambda: {"111":(NODE,"lxc")})
        create = dict(command="create-attachment",node=NODE,attachment_id=aid,share_id=SID,
                      guest_type="lxc",vmid="111",guest_instance="e"*64,subdir="",guest_path="/mnt/media")
        a = self.call(create, **kwargs)["attachment"]
        self.assertFalse(a["desired_attached"])
        self.assertFalse(a["startup_enabled"])
        self.store.enqueue.assert_not_called()
        self.assertEqual(self.call(dict(command="attachment-catalog",node=NODE),**kwargs)["guests"],
                         [{"vmid":"111","type":"lxc"}])
        change = dict(command="set-attachment-policy",node=NODE,attachment_id=aid,
                      expected_revision=1,desired_attached=True,startup_enabled=False)
        self.assertEqual(self.call(change,**kwargs)["attachment"]["revision"],2)
        with self.assertRaises(cm.ConfigError):
            self.call(change,**kwargs)
        prep = dict(command="prepare-attachment-action",node=NODE,attachment_id=aid,
                    expected_revision=2,action="attachment-attach")
        result = self.call(prep,**kwargs)
        self.assertEqual(result["request"]["scope"]["attachment_id"],aid)
        self.store.enqueue.assert_not_called()
        message = dict(command="enqueue",node=NODE,request=result["request"],approval_digest=result["approval_digest"])
        with self.assertRaises(cm.ConfigError):
            self.call(message,**{**kwargs,"owners":lambda:{"111":("other","lxc")}})
        self.assertEqual(self.call(message,**kwargs)["operation"]["state"]["status"],"queued")

    def test_detect_guest_id_type_and_owner(self):
        msg=dict(command="create-attachment",node=NODE,attachment_id="b"*32,share_id=SID,
                 vmid="111",guest_instance="e"*64,subdir="",guest_path="/mnt/media")
        publish=Mock(side_effect=lambda r,rev:r)
        for typ in ("vm","lxc"):
            roster=lambda:{ "111":(NODE,typ) }
            result=self.call(msg,publish_attachment=publish,owners=roster)
            self.assertEqual(result["attachment"]["type"],typ)
            self.assertEqual(self.call({"command":"resolve-guest","node":NODE,"vmid":"111"},owners=roster)["guest"],
                             {"vmid":"111","node":NODE,"type":typ,"guest_instance":"e"*64})
        for roster in ({},{"111":("other","vm")}):
            with self.assertRaises(cm.ConfigError):
                self.call(msg,publish_attachment=publish,owners=lambda:roster)
        self.assertEqual(publish.call_count,2)
        scope=Mock(mode="clustered",node=NODE,members=frozenset({NODE,"other"}))
        result=w.cluster_metadata({"command":"resolve-guest","node":NODE,"vmid":"111"},
             read_scope=lambda:scope,owners=lambda:{"111":("other","vm")})
        self.assertEqual(result["guest"]["node"],"other")

    def test_attachment_creation_rejects_remote_guest_and_invalid_paths(self):
        base=dict(command="create-attachment",node=NODE,attachment_id="b"*32,share_id=SID,
                  guest_type="lxc",vmid="111",guest_instance="e"*64,subdir="",guest_path="/mnt/media")
        publish=Mock()
        for patch,owner in [({},("other","lxc")),({},(NODE,"vm")),
                            ({"subdir":"../escape"},(NODE,"lxc")),({"guest_path":"relative"},(NODE,"lxc")),
                            ({"password":"forbidden"},(NODE,"lxc"))]:
            with self.assertRaises(cm.ConfigError):
                self.call({**base,**patch},publish_attachment=publish,owners=lambda:{"111":owner})
        publish.assert_not_called()

    def test_socket_peer_and_duplicate_json(self):
        for raw,uid,expected in [(b'{"command":"catalog","command":"create-share"}',os.getuid(),False),
                                 (b'{"command":"catalog"}',os.getuid()+1,None),
                                 (b'{"command":"catalog"}',os.getuid(),True)]:
            left,right=socket.socketpair()
            with left,right:
                left.sendall(raw);left.shutdown(socket.SHUT_WR)
                run=Mock(return_value={"result":"test"})
                w.handle(right,uid,run)
                right.shutdown(socket.SHUT_WR)
                data=left.recv(4096)
                if expected is None:
                    self.assertEqual(data,b"")
                else:
                    self.assertEqual(json.loads(data)["ok"],expected)
                self.assertEqual(run.call_count,1 if expected else 0)


if __name__ == "__main__":
    unittest.main()
