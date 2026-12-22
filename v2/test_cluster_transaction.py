import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import config_manager as cm
import cluster_catalog as cc
import cluster_transaction as ct
import operation_queue as q
import web_write_broker as w
from test_config_manager import example, NODE

class NativeTransactionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory=Path(self.tmp.name)/"share-manager"/"shares"
        self.root=self.directory.parent/"operations"
        self.scope=cc.Scope(NODE,"clustered",frozenset({NODE,"pve02"}))
        self.record=example()
    def call(self,command,**fields):
        return ct.dispatch({"command":command,"node":NODE,**fields},100,
                  read_scope=lambda:self.scope,directory=self.directory,queue_root=self.root,clock=lambda:0)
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
