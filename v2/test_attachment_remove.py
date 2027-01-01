"""Regression tests for metadata-only removal while the guest is running."""
from contextlib import nullcontext
import unittest
from test_attachment_manager import IdentityFixture, INSTANCE
from unittest.mock import Mock, patch

import attachment_apply as aa
import config_manager as cm
import web_write_broker as w

SID="a"*32
AID="b"*32
NODE="node-a"


class AttachmentRemoveTest(IdentityFixture):
    def setUp(self):
        super().setUp()
        self.share=w.create_record(dict(share_id=SID,name="docker",server="nas.invalid",policy="on-demand"),NODE)
        self.item=dict(schema_version=1,revision=1,id=AID,share_id=SID,type="vm",vmid="127",guest_instance=INSTANCE,
                       subdir="",guest_path="/mnt/nas/docker",desired_attached=False,startup_enabled=False,
                       allowed_nodes=[NODE])
        self.row={**self.item,"configured":False,"recorded_attached":False,"mapping_matches":None,
                  "owner_node":NODE,"ownership":"local","slot_conflict":False,"runtime":"unknown",
                  "service_enabled":False,"service_active":"inactive","unit_file_state":"not-found"}
        self.records=[self.item]
        self.obs=dict(ok=True,read_only=True,mode="standalone",node=NODE,warning_count=0,
                      inventory_complete_for_absence=True,attachments=[{"observed":self.row}])
        self.stop=Mock(side_effect=cm.ConfigError("guest-not-stopped"))
        self.no_device=Mock()
        self.no_unit=Mock()
        self.cli=Mock()
        self.delete=Mock(side_effect=self.erase)

    def erase(self,record,row):
        self.records.clear()
        self.obs["attachments"]=[]

    def run_action(self,action="attachment-remove",mode="standalone"):
        self.obs["mode"]=mode
        with patch.object(aa.os,"geteuid",return_value=0):
            return aa.execute(action,NODE,AID,lambda:None,observe=lambda:self.obs,
                lock=lambda _:nullcontext(),check_cli=lambda:None,get_cli=lambda:"cli",
                definitions=lambda:self.records,shares=lambda:[self.share],
                owners=lambda:{"127":(NODE,"vm")},check_stopped=self.stop,
                check_no_device=self.no_device,check_no_unit=self.no_unit,call=self.cli,
                delete=self.delete,mode=mode,check_node=lambda:NODE)

    def test_detached_running_vm_remove(self):
        self.assertEqual(self.run_action()[:2],("succeeded","attachment-removed"))
        self.stop.assert_not_called()
        self.cli.assert_not_called()
        self.delete.assert_called_once()
        self.assertEqual(self.no_device.call_count,2)
        self.assertEqual(self.no_unit.call_count,2)
        self.assertEqual(self.records,[])

    def test_cluster_executor_same_metadata_path(self):
        self.assertEqual(self.run_action(mode="clustered")[:2],("succeeded","attachment-removed"))
        self.stop.assert_not_called()
        self.cli.assert_not_called()

    def test_actual_detach_still_requires_stopped_guest(self):
        self.row.update(configured=True,recorded_attached=True,mapping_matches=True)
        self.assertEqual(self.run_action("attachment-detach")[:2],("blocked","guest-not-stopped"))
        self.stop.assert_called_once()
        self.delete.assert_not_called()
        self.cli.assert_not_called()

    def test_configured_or_live_runtime_cannot_be_removed(self):
        self.row.update(configured=True,recorded_attached=True,mapping_matches=True)
        self.assertEqual(self.run_action()[:2],("blocked","attachment-still-attached"))
        self.row.update(configured=False,recorded_attached=False,mapping_matches=None,runtime="matching")
        self.assertEqual(self.run_action()[:2],("blocked","attachment-runtime-still-present"))
        self.delete.assert_not_called()

    def test_remaining_mapping_or_unit_blocks_removal(self):
        self.no_device.side_effect=cm.ConfigError("vm-mapping-still-referenced")
        self.assertEqual(self.run_action()[:2],("blocked","vm-mapping-still-referenced"))
        self.no_device.side_effect=None
        self.no_unit.side_effect=cm.ConfigError("attachment-unit-remains")
        self.assertEqual(self.run_action()[:2],("blocked","attachment-unit-remains"))
        self.delete.assert_not_called()

    def test_unregistered_definition_removal_still_checks_absence(self):
        self.obs["attachments"]=[]
        self.assertEqual(self.run_action()[:2],("succeeded","attachment-removed"))
        self.stop.assert_not_called()
        self.assertEqual(self.no_device.call_count,2)
        self.assertEqual(self.no_unit.call_count,2)
