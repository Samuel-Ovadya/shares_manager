"""Targeted desired attachment catalog tests; no guest mutations."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import attachment_manager as a
import config_manager as cm
import share_teardown as t
import watcher
from test_watcher import NODE, SID, AID, OTHER, desired, attachment, inventory, compare


def definition(**kw):
    d = {"schema_version":1,"revision":1,"id":AID,"share_id":SID,"type":"vm",
         "vmid":"102","subdir":"","guest_path":"","desired_attached":True,"startup_enabled":False}
    d.update(kw)
    return d


class AttachmentCatalog(unittest.TestCase):
    def test_strict_non_node_bound_schema(self):
        self.assertEqual(a.validate(definition()), definition())
        for change in ({"owner_node":NODE},{"subdir":"a/../b"},{"subdir":"/root"},
                       {"guest_path":"/mnt/../etc"},{"type":"lxc"},{"vmid":"01"},
                       {"startup_enabled":True,"desired_attached":False},
                       {"revision":True},{"subdir":"a\\b"}):
            with self.subTest(change=change), self.assertRaises(cm.ConfigError):
                a.validate(definition(**change))

    def test_conflicting_guest_paths(self):
        first = definition(type="lxc",guest_path="/data")
        second = definition(id=OTHER,type="lxc",guest_path="/data/sub",subdir="other")
        with self.assertRaises(cm.ConfigError):
            a.validate_collection([first,second])
        self.assertEqual(len(a.validate_collection([first,{**second,"guest_path":"/other"}])),2)

    def test_cas_reference_and_immutable_identity(self):
        old=definition()
        self.assertEqual(a.proposed([],old,0,[desired()]),[old])
        update={**old,"revision":2,"startup_enabled":True}
        self.assertEqual(a.proposed([old],update,1,[desired()]),[update])
        for candidate, revision, shares in ((update,0,[desired()]),({**update,"vmid":"103"},1,[desired()]),
                                            (old,0,[])):
            with self.assertRaises(cm.ConfigError):
                a.proposed([old],candidate,revision,shares)

    def test_publication_does_not_create_legacy_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent=Path(tmp)
            directory=parent/"attachment-definitions"
            self.assertEqual(a.list_definitions(directory),[])
            a.publish(directory,definition(),0,[desired()],lambda:None)
            self.assertEqual(a.list_definitions(directory),[definition()])
            self.assertFalse((parent/"attachments").exists())
            with self.assertRaises(cm.ConfigError):
                a.publish(directory,definition(),0,[desired()],lambda:None)

    def test_owner_moves_without_changing_definition(self):
        d=definition()
        before=a.compare([d],[desired()],compare(),{"102":(NODE,"vm")},{NODE})
        after=a.compare([d],[desired()],compare(),{"102":("pve02","vm")},None)
        self.assertEqual(before["definitions"][0]["required_share_node"],NODE)
        row=after["definitions"][0]
        self.assertEqual(row["required_share_node"],"pve02")
        self.assertIn("required-share-not-assigned",row["findings"])
        self.assertIn("attachment-owner-observation-mismatch",row["findings"])
        self.assertEqual(before["fingerprint"],after["fingerprint"])
        self.assertEqual(row["migration_readiness"],"not-validated")

    def test_unknown_or_wrong_guest_type_does_not_route(self):
        row=a.compare([definition()],[desired()],compare(),{"102":(NODE,"lxc")},{NODE})["definitions"][0]
        self.assertIsNone(row["required_share_node"])
        self.assertIn("guest-owner-unknown",row["findings"])

    def test_desired_only_attachment_detected_without_claiming_absence(self):
        observed=compare(obs=inventory(attachments=[]))
        row=a.compare([definition()],[desired()],observed,{"102":(NODE,"vm")},{NODE})["definitions"][0]
        self.assertEqual(row["registration"],"not-observed")

    def test_legacy_state_drift_and_unmanaged(self):
        observed=compare()
        result=a.compare([definition(desired_attached=False)],[desired()],observed,{"102":(NODE,"vm")},{NODE})
        self.assertIn("attachment-state-drift",result["definitions"][0]["findings"])
        self.assertEqual(a.compare([],[desired()],observed,{}, {NODE})["unmanaged_observed_ids"],[AID])

    def test_import_preview_preserves_identity_and_uses_config_not_runtime(self):
        observed=compare(obs=inventory(attachments=[attachment(runtime="unknown",observed_guest_paths=None)]))
        result=a.preview_import(observed,[desired()],[])
        self.assertEqual(result["attachments"],[definition()])
        self.assertEqual(result["skipped"],[])

    def test_lxc_import_does_not_require_vm_mapping(self):
        observed=compare(obs=inventory(attachments=[attachment(type="lxc",guest_path="/data",
                                                                 mapping_matches=None)]))
        result=a.preview_import(observed,[desired()],[])
        self.assertEqual(result["attachments"],[definition(type="lxc",guest_path="/data")])

    def test_import_blocks_conflict_or_unknown_startup(self):
        for change in ({"service_enabled":None},{"configured":False},{"mapping_matches":False}):
            obs=compare(obs=inventory(attachments=[attachment(**change)]))
            result=a.preview_import(obs,[desired()],[])
            self.assertEqual(result["attachments"],[])
            self.assertEqual(result["skipped"][0]["reason"],"attachment-needs-review")

    def test_desired_definition_blocks_teardown_before_guest_probe(self):
        obs=compare(obs=inventory(attachments=[]))
        obs["attachment_catalog"]=a.compare([definition()],[desired()],obs,{"102":(NODE,"vm")},{NODE})
        with self.assertRaisesRegex(cm.ConfigError,"desired-attachment-reference"):
            t.dependencies_clear(desired(),NODE,obs)

    def test_observer_blocks_owner_change_during_poll(self):
        with patch.object(watcher.os,"geteuid",return_value=0), \
             patch.object(watcher,"deployment",return_value=(NODE,"standalone",{NODE},None)), \
             patch.object(cm,"list_definitions",return_value=[desired()]), \
             patch.object(a,"list_definitions",return_value=[definition()]), \
             patch.object(a,"guest_owners",side_effect=[{"102":(NODE,"vm")},{"102":("pve02","vm")}]), \
             patch.object(watcher,"registration_manifest",return_value={SID:(1,)}), \
             patch.object(watcher,"trusted_cli"),patch.object(watcher,"run_inventory",return_value=inventory()):
            with self.assertRaisesRegex(cm.ConfigError,"guest-owner-changed"):
                watcher.observe()


if __name__=="__main__":
    unittest.main()
