import tempfile
import unittest
from test_attachment_manager import IdentityFixture, INSTANCE
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import attachment_manager as am
import cluster_preview_worker as cp
import config_manager as cm
import operation_queue as q
import watcher
import web_write_broker as w

SID="a"*32
AID="b"*32

class PlacementTest(IdentityFixture):
    def setUp(self):
        super().setUp()
        self.share=w.create_record(dict(share_id=SID,name="media",server="nas.invalid",policy="on-demand"),"a")
        self.share["nodes"]["b"]={"mount_policy":"on-demand"}
        self.item=dict(schema_version=1,revision=1,id=AID,share_id=SID,type="vm",vmid="111",guest_instance=INSTANCE,subdir="",guest_path="",desired_attached=True,startup_enabled=False,allowed_nodes=["a","b"])
        self.roster={"111":("a","vm")}
        self.scope=SimpleNamespace(mode="clustered",node="b",members={"a","b","c"})
        self.row=dict(id=SID,assignment="assigned",registration="present",identity_matches=True,
                      credential_readiness="provisioned",observed={"mount_state":"absent"})
        self.obs=dict(ok=True,read_only=True,node="b",mode="clustered",warning_count=0,
                      inventory_complete_for_absence=True,catalog_fingerprint=watcher.fingerprint([self.share]),
                      shares=[self.row],attachment_catalog={"fingerprint":am.fingerprint([self.item])},
                      attachments=[dict(id=AID,observed={**self.item,"configured":True,"owner_node":"b","ownership":"local","slot_conflict":False,"mapping_matches":True})])
        self.tx=Mock(side_effect=lambda m:{"errors":[],"operations":[]} if m["command"]=="queue-list" else {})
        self.tracker=cp.MigrationTracker()
    def follow(self):
        return cp.follow_migration("b",self.tracker,transaction=self.tx,observe=lambda:self.obs,
               catalog=lambda:[self.share],attachments=lambda:[self.item],owners=lambda:self.roster,
               read_scope=lambda:self.scope,clock=lambda:1)
    def test_guest_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            conf=root/"nodes"/"a"/"qemu-server"/"111.conf"
            conf.parent.mkdir(parents=True)
            conf.write_text("name: My-VM\nsecret: not-exposed\n[snapshot]\nname: old\n")
            self.assertEqual(am.guest_catalog(self.roster,{"a"},root),[dict(vmid="111",node="a",type="vm",name="My-VM")])
    def test_placement_checks(self):
        am.check_placement(self.item,self.share,"a",self.scope.members)
        with self.assertRaises(cm.ConfigError):
            am.check_placement({**self.item,"allowed_nodes":["a","c"]},self.share,"a",self.scope.members)
        with self.assertRaises(cm.ConfigError):
            am.check_placement({**self.item,"allowed_nodes":["b"]},self.share,"a",self.scope.members)
        self.assertTrue(am.allowed_on(self.item,"b"))
        self.assertFalse(am.allowed_on(self.item,"c"))
        legacy={k:v for k,v in self.item.items() if k!="allowed_nodes"}
        self.assertEqual(am.validate(legacy),legacy)
    def test_migration_single_scoped_mount(self):
        self.assertFalse(self.follow())
        self.roster["111"]=("b","vm")
        self.assertTrue(self.follow())
        msg=self.tx.call_args.args[0]
        req=q.validate_request(msg["request"])
        self.assertEqual(req["operation_type"],"share-mount")
        self.assertEqual(req["scope"]["attachment_id"],AID)
        self.assertEqual(req["target_node"],"b")
        with self.assertRaises(cm.ConfigError):
            w.validate(dict(command="enqueue",node="b",request=req,approval_digest=q.digest(req)))
        self.assertFalse(self.follow()) # unchanged owner; no remount
    def test_manual_and_disallowed_and_first_scan(self):
        self.roster["111"]=("b","vm")
        self.assertFalse(self.follow()) # baseline
        self.roster["111"]=("a","vm")
        self.assertFalse(self.follow())
        self.share["nodes"]["b"]["mount_policy"]="manual"
        self.roster["111"]=("b","vm")
        self.assertFalse(self.follow())
        self.assertFalse(self.tx.called)
        self.item["allowed_nodes"]=["a"]
        self.tracker=cp.MigrationTracker()
        self.roster["111"]=("a","vm")
        self.assertFalse(self.follow())
        self.roster["111"]=("b","vm")
        self.assertFalse(self.follow())
    def test_already_mounted_then_unmounted(self):
        self.assertFalse(self.follow())
        self.roster["111"]=("b","vm")
        self.row["observed"]["mount_state"]="matching"
        self.assertFalse(self.follow())
        self.row["observed"]["mount_state"]="absent"
        self.assertFalse(self.follow())
        self.assertFalse(any(c.args[0]["command"]=="queue-enqueue-effect" for c in self.tx.call_args_list))
