import tempfile
import unittest
from test_attachment_manager import IdentityFixture, INSTANCE
from pathlib import Path
from unittest.mock import Mock, patch

import attachment_manager as am
import config_manager as cm
import cluster_catalog as cc
import cluster_transaction as ct
import operation_queue as q
import web_write_broker as w
from test_config_manager import example, NODE

class NativeTransactionTests(IdentityFixture):
    def setUp(self):
        super().setUp()
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory=Path(self.tmp.name)/"share-manager"/"shares"
        self.root=self.directory.parent/"operations"
        self.scope=cc.Scope(NODE,"clustered",frozenset({NODE,"pve02"}))
        self.record=example()
        self.attachment_dir=self.directory.parent/"attachment-definitions"
        self.owners={"112":(NODE,"lxc")}
        self.legacy="a"*64
        self.attachment={"schema_version":1,"id":"b"*32,"revision":1,"share_id":self.record["id"],
                         "type":"lxc","vmid":"112","guest_instance":INSTANCE,"subdir":"","guest_path":"/mnt/share",
                         "desired_attached":False,"startup_enabled":False}
    def transaction(self,message):
        return {"ok":True,**ct.dispatch(message,100,
                  read_scope=lambda:self.scope,directory=self.directory,queue_root=self.root,clock=lambda:0,
                  attachment_directory=self.attachment_dir,owners=lambda:self.owners,
                  legacy_fingerprint=lambda:self.legacy)}
    def call(self,command,**fields):
        return self.transaction({"command":command,"node":self.scope.node,**fields})
    def test_native_deassignment_is_local_only_and_guarded(self):
        self.record={**self.record,"distribution":"selected-nodes",
                     "nodes":{NODE:{"mount_policy":"always"},"pve02":{"mount_policy":"manual"}}}
        self.call("publish-share",candidate=self.record,expected_revision=0)
        sid=self.record["id"]
        candidate={**self.record,"revision":2,"nodes":{"pve02":{"mount_policy":"manual"}}}
        with self.assertRaises(cm.ConfigError):
            self.call("publish-share",candidate=candidate,expected_revision=1)
        with patch.object(ct.share_teardown,"artifacts",return_value=[Path(self.tmp.name)/"remnant"]), \
             patch.object(ct.share_teardown,"mount_safe"):
            remnant=Path(self.tmp.name)/"remnant"
            remnant.touch()
            with self.assertRaises(cm.ConfigError):
                self.call("deassign-local-share",share_id=sid,expected_revision=1,legacy_fingerprint=self.legacy)
            remnant.unlink()
            with self.assertRaises(cm.ConfigError):
                self.call("deassign-local-share",share_id=sid,expected_revision=1,legacy_fingerprint="f"*64)
            self.call("publish-attachment",candidate=self.attachment,expected_revision=0,legacy_fingerprint=self.legacy)
            with self.assertRaises(cm.ConfigError):
                self.call("deassign-local-share",share_id=sid,expected_revision=1,legacy_fingerprint=self.legacy)
            (self.attachment_dir/(self.attachment["id"]+".json")).unlink()
            result=self.call("deassign-local-share",share_id=sid,expected_revision=1,legacy_fingerprint=self.legacy)
            self.assertEqual(result["share"],candidate)
            self.scope=cc.Scope("pve02","clustered",self.scope.members)
            with self.assertRaises(cm.ConfigError):
                self.call("deassign-local-share",share_id=sid,expected_revision=2,legacy_fingerprint=self.legacy)

    def test_native_delete_last_share(self):
        self.record={**self.record,"distribution":"selected-nodes","nodes":{NODE:{"mount_policy":"manual"}}}
        self.call("publish-share",candidate=self.record,expected_revision=0)
        sid=self.record["id"]
        def delete(rev=1):
            return self.call("delete-last-share",share_id=sid,expected_revision=rev,legacy_fingerprint=self.legacy)
        with patch.object(ct.share_teardown,"artifacts",return_value=[Path(self.tmp.name)/"remnant"]), \
             patch.object(ct.share_teardown,"mount_safe"):
            remnant=Path(self.tmp.name)/"remnant"
            remnant.touch()
            with self.assertRaises(cm.ConfigError):
                delete()
            remnant.unlink()
            with self.assertRaises(cm.ConfigError):
                delete(2)
            self.call("publish-attachment",candidate=self.attachment,expected_revision=0,legacy_fingerprint=self.legacy)
            with self.assertRaises(cm.ConfigError):
                delete()
            (self.attachment_dir/(self.attachment["id"]+".json")).unlink()
            self.assertEqual(delete()["deleted_share_id"],sid)
            self.assertEqual(cm.list_definitions(self.directory),[])

    def test_native_transaction_catalog_and_preview_queue(self):
        self.call("publish-share",candidate=self.record,expected_revision=0)
        request=q.prepare([self.record],NODE,self.record["id"])
        rec=self.call("queue-enqueue-preview",request=request,approval_digest=q.digest(request))["operation"]
        self.assertEqual(rec["state"]["status"],"queued")
        self.assertEqual(self.call("queue-get",operation_id=request["operation_id"])["operation"]["request"],request)
        self.call("queue-claim-preview",operation_id=request["operation_id"],revision=1,worker_id="1"*32,boot_id="2"*32)
        changed={**self.record,"revision":2}
        with self.assertRaises(cm.ConfigError): self.call("publish-share",candidate=changed,expected_revision=1)
        self.assertEqual(cm.read_json(self.directory/(self.record["id"]+".json")),self.record)
    def test_deadline_scope_and_effect_commands(self):
        with self.assertRaises(cm.ConfigError):
            ct.dispatch({"command":"check","node":NODE},0,read_scope=lambda:self.scope,clock=lambda:0)
        self.call("publish-share",candidate=self.record,expected_revision=0)
        req=q.prepare_action([self.record],NODE,"share-mount",self.record["id"])
        with self.assertRaises(cm.ConfigError): self.call("queue-enqueue-preview",request=req,approval_digest=q.digest(req))
        with self.assertRaises(cm.ConfigError): self.call("exec",command_line="false")
        with self.assertRaises(cm.ConfigError):
            ct.dispatch({"command":"check","node":NODE},100,read_scope=Mock(side_effect=[self.scope,cc.Scope(NODE,"clustered",frozenset({NODE}))]),clock=lambda:0)
    def test_cluster_broker_assigns_node_preserving_existing_assignment(self):
        old={**self.record,"distribution":"selected-nodes","nodes":{"pve02":{"mount_policy":"manual"}}}
        txn=Mock(side_effect=lambda m:{"ok":True,"share":m["candidate"]})
        result=w.cluster_metadata({"command":"assign-node","node":NODE,"share_id":old["id"],"expected_revision":1,"policy":"always"},
              read_scope=lambda:self.scope,catalog=lambda:[old],transaction=txn)
        self.assertEqual(result["share"]["nodes"],{"pve02":{"mount_policy":"manual"},NODE:{"mount_policy":"always"}})
        self.assertEqual(result["share"]["revision"],2)
        with self.assertRaises(cm.ConfigError):
            w.cluster_metadata({"command":"prepare-action","node":NODE,"share_id":old["id"],"expected_revision":1,"action":"share-mount"},read_scope=lambda:self.scope,catalog=lambda:[old],transaction=txn)
        self.assertEqual(txn.call_count,1)

    def test_preview_worker_claims_and_finishes_real_queue(self):
        import cluster_preview_worker as worker
        import watcher
        self.call("publish-share",candidate=self.record,expected_revision=0)
        req=q.prepare([self.record],NODE,self.record["id"])
        self.call("queue-enqueue-preview",request=req,approval_digest=q.digest(req))
        def transaction(message):
            return {"ok":True,**ct.dispatch(message,100,read_scope=lambda:self.scope,
                         directory=self.directory,queue_root=self.root,clock=lambda:0)}
        observation={"ok":True,"read_only":True,"node":NODE,"mode":"clustered",
                     "catalog_fingerprint":watcher.fingerprint([self.record]),
                     "observed_at":q.iso(q.utcnow()),"warning_count":0,
                     "shares":[{"id":self.record["id"],"desired_revision":1,"findings":[]}],"attachments":[]}
        result=worker.consume(NODE,"1"*32,"2"*32,transaction=transaction,
                              observe=lambda *_:{**observation,"observed_at":q.iso(q.utcnow())},catalog=lambda:[self.record],read_scope=lambda:self.scope)
        self.assertTrue(result["processed"])
        self.assertEqual(result["operation"]["state"]["status"],"succeeded")
        self.assertEqual(self.call("queue-get",operation_id=req["operation_id"])["operation"]["state"]["result_code"],"preview-generated")


    def test_effect_reservation_blocks_running_and_uncertain_across_nodes(self):
        for status in ("running","uncertain"):
            records=[{"request":{"operation_type":"share-mount","target_node":"pve02"},"state":{"status":status}}]
            with self.assertRaises(cm.ConfigError):
                ct.effect_reservation_clear(records)
        ct.effect_reservation_clear([{"request":{"operation_type":"share-mount"},"state":{"status":"succeeded"}}])
        ct.effect_reservation_clear([{"request":{"operation_type":"reconcile-preview"},"state":{"status":"uncertain"}}])

    def test_cluster_attachment_publication_conflict_and_owner_change(self):
        self.call("publish-share",candidate=self.record,expected_revision=0)
        msg={"command":"create-attachment","node":NODE,"attachment_id":self.attachment["id"],
             "share_id":self.record["id"],"vmid":"112","guest_instance":INSTANCE,"guest_type":"lxc","subdir":"","guest_path":"/mnt/share"}
        kwargs=dict(read_scope=lambda:self.scope,catalog=lambda:[self.record],transaction=self.transaction,
                    attachments=lambda:am.list_definitions(self.attachment_dir),owners=lambda:self.owners,
                    observe=lambda:{"ok":True,"read_only":True,"mode":"clustered","node":NODE,
                                    "warning_count":0,"attachments":[]},legacy_fingerprint=lambda:self.legacy)
        self.assertEqual(w.cluster_metadata(msg,**kwargs)["attachment"],self.attachment)
        change={"command":"set-attachment-policy","node":NODE,"attachment_id":self.attachment["id"],
                "expected_revision":1,"desired_attached":True,"startup_enabled":False}
        self.assertEqual(w.cluster_metadata(change,**kwargs)["attachment"]["revision"],2)
        with self.assertRaises(cm.ConfigError):
            w.cluster_metadata(change,**kwargs)
        self.owners["112"]=("pve02","lxc")
        with self.assertRaises(cm.ConfigError):
            self.call("publish-attachment",candidate={**self.attachment,"revision":3},
                      expected_revision=2,legacy_fingerprint=self.legacy)
        self.owners["112"]=(NODE,"lxc")
        with self.assertRaises(cm.ConfigError):
            self.call("publish-attachment",candidate={**self.attachment,"revision":3},
                      expected_revision=2,legacy_fingerprint="0"*64)
        self.assertEqual(am.list_definitions(self.attachment_dir)[0]["revision"],2)

    def test_migration_mount_owner_and_placement_rechecked(self):
        self.call("publish-share",candidate=self.record,expected_revision=0)
        item={**self.attachment,"desired_attached":True,"allowed_nodes":sorted(self.scope.members)}
        self.call("publish-attachment",candidate=item,expected_revision=0,legacy_fingerprint=self.legacy)
        req=q.prepare_migration_mount([self.record],[item],NODE,item["id"])
        self.call("queue-enqueue-effect",request=req,approval_digest=q.digest(req))
        claim=self.call("queue-claim-effect",operation_id=req["operation_id"],revision=1,
                        worker_id="1"*32,boot_id="2"*32)["operation"]["state"]["claim"]
        self.assertTrue(self.call("queue-check-effect",operation_id=req["operation_id"],claim=claim,request=req)["approved"])
        self.owners["112"]=("pve02","lxc")
        with self.assertRaises(cm.ConfigError):
            self.call("queue-check-effect",operation_id=req["operation_id"],claim=claim,request=req)
        self.call("queue-finish-effect",operation_id=req["operation_id"],claim=claim,
                  status="blocked",code="share-preconditions-failed",result=None)

    def test_global_effect_claim_and_explicit_review(self):
        self.call("publish-share",candidate=self.record,expected_revision=0)
        a=q.prepare_action([self.record],NODE,"share-mount",self.record["id"])
        self.call("queue-enqueue-effect",request=a,approval_digest=q.digest(a))
        claim=self.call("queue-claim-effect",operation_id=a["operation_id"],revision=1,worker_id="1"*32,boot_id="2"*32)["operation"]["state"]["claim"]
        self.assertTrue(self.call("queue-check-effect",operation_id=a["operation_id"],claim=claim,request=a)["approved"])
        self.scope=cc.Scope("pve02","clustered",self.scope.members)
        b=q.prepare_action([self.record],"pve02","share-mount",self.record["id"])
        self.call("queue-enqueue-effect",request=b,approval_digest=q.digest(b))
        self.assertTrue(self.call("queue-claim-effect",operation_id=b["operation_id"],revision=1,worker_id="3"*32,boot_id="4"*32)["busy"])
        self.scope=cc.Scope(NODE,"clustered",self.scope.members)
        with self.assertRaises(cm.ConfigError):
            self.call("queue-review-effect",operation_id=a["operation_id"],revision=2)
        self.call("queue-finish-effect",operation_id=a["operation_id"],claim=claim,status="uncertain",
                  code="abandoned-claim",result=None)
        with self.assertRaises(cm.ConfigError):
            self.call("publish-share",candidate={**self.record,"revision":2},expected_revision=1)
        self.assertEqual(self.call("queue-review-effect",operation_id=a["operation_id"],revision=3)["operation"]["state"]["status"],"reviewed")
        self.scope=cc.Scope("pve02","clustered",self.scope.members)
        self.assertEqual(self.call("queue-claim-effect",operation_id=b["operation_id"],revision=1,worker_id="3"*32,boot_id="4"*32)["operation"]["state"]["status"],"running")

    def test_cluster_worker_checks_approval_and_runs_only_when_opted_in(self):
        import cluster_preview_worker as worker
        self.call("publish-share",candidate=self.record,expected_revision=0)
        req=q.prepare_action([self.record],NODE,"share-mount",self.record["id"])
        self.call("queue-enqueue-effect",request=req,approval_digest=q.digest(req))
        def apply(action,node,sid,approval,*,mode,check_node):
            self.assertEqual((action,node,sid,mode,check_node()),("share-mount",NODE,self.record["id"],"clustered",NODE))
            approval()
            return "succeeded","share-mounted",{"share_id":sid,"changed":True}
        stub=Mock(side_effect=apply)
        kwargs=dict(transaction=self.transaction,catalog=lambda:[self.record],read_scope=lambda:self.scope,apply_share=stub)
        self.assertFalse(worker.consume(NODE,"1"*32,"2"*32,**kwargs)["processed"])
        stub.assert_not_called()
        self.assertEqual(worker.consume(NODE,"1"*32,"2"*32,effects=True,**kwargs)["operation"]["state"]["status"],"succeeded")
        stub.assert_called_once()

    def test_attachment_effect_rechecks_owner_before_effect(self):
        self.call("publish-share",candidate=self.record,expected_revision=0)
        self.call("publish-attachment",candidate=self.attachment,expected_revision=0,legacy_fingerprint=self.legacy)
        req=q.prepare_attachment([self.record],[self.attachment],NODE,"attachment-register",self.attachment["id"])
        self.call("queue-enqueue-effect",request=req,approval_digest=q.digest(req))
        claim=self.call("queue-claim-effect",operation_id=req["operation_id"],revision=1,worker_id="1"*32,boot_id="2"*32)["operation"]["state"]["claim"]
        self.owners["112"]=("pve02","lxc")
        with self.assertRaises(cm.ConfigError):
            self.call("queue-check-effect",operation_id=req["operation_id"],claim=claim,request=req)

    def test_legacy_fingerprint_detects_changes_and_rejects_symlinks(self):
        legacy=self.directory.parent/"attachments"
        legacy.mkdir(parents=True)
        path=legacy/(self.attachment["id"]+".conf")
        path.write_text("one")
        before=am.legacy_fingerprint(legacy)
        path.write_text("two")
        self.assertNotEqual(before,am.legacy_fingerprint(legacy))
        path.unlink()
        path.symlink_to("/etc/passwd")
        with self.assertRaises(OSError):
            am.legacy_fingerprint(legacy)

    def test_native_attachment_removal_preserves_effect_result(self):
        import attachment_apply
        self.call("publish-share",candidate=self.record,expected_revision=0)
        self.call("publish-attachment",candidate=self.attachment,expected_revision=0,legacy_fingerprint=self.legacy)
        req=q.prepare_attachment([self.record],[self.attachment],NODE,"attachment-remove",self.attachment["id"])
        self.call("queue-enqueue-effect",request=req,approval_digest=q.digest(req))
        oid=req["operation_id"]
        claim=self.call("queue-claim-effect",operation_id=oid,revision=1,worker_id="1"*32,boot_id="2"*32)["operation"]["state"]["claim"]
        legacy_dir=self.directory.parent/"attachments"
        legacy_dir.mkdir()
        erase=attachment_apply.erase
        with patch.object(attachment_apply,"erase",side_effect=lambda *a,**kw:erase(*a,legacy_directory=legacy_dir,**kw)):
            self.assertTrue(self.call("queue-remove-attachment-effect",operation_id=oid,claim=claim,request=req,
                                      legacy_present=False,legacy_fingerprint=self.legacy)["approved"])
        self.assertEqual(am.list_definitions(self.attachment_dir),[])
        result=self.call("queue-finish-effect",operation_id=oid,claim=claim,status="succeeded",code="attachment-removed",
                         result={"attachment_id":self.attachment["id"],"changed":True})
        self.assertEqual(result["operation"]["state"]["status"],"succeeded")

    def test_abandoned_effect_never_replayed(self):
        import cluster_preview_worker as worker
        self.call("publish-share",candidate=self.record,expected_revision=0)
        req=q.prepare_action([self.record],NODE,"share-mount",self.record["id"])
        self.call("queue-enqueue-effect",request=req,approval_digest=q.digest(req))
        self.call("queue-claim-effect",operation_id=req["operation_id"],revision=1,worker_id="1"*32,boot_id="2"*32)
        apply=Mock()
        result=worker.consume(NODE,"3"*32,"4"*32,transaction=self.transaction,catalog=lambda:[self.record],
                              read_scope=lambda:self.scope,apply_share=apply,effects=True)
        self.assertEqual(result["abandoned"],1)
        apply.assert_not_called()
        self.assertEqual(self.call("queue-get",operation_id=req["operation_id"])["operation"]["state"]["status"],"uncertain")
