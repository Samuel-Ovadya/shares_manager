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

INSTANCE = "e"*64

class IdentityFixture(unittest.TestCase):
    def setUp(self):
        for name in ("lookup", "current"):
            mock = patch.object(a.gi, name, return_value=INSTANCE)
            mock.start()
            self.addCleanup(mock.stop)


def definition(**kw):
    d = {"schema_version":1,"revision":1,"id":AID,"share_id":SID,"type":"vm",
         "vmid":"102","guest_instance":INSTANCE,"subdir":"","guest_path":"","desired_attached":True,"startup_enabled":False}
    d.update(kw)
    return d


class AttachmentCatalog(IdentityFixture):
    def test_strict_non_node_bound_schema(self):
        self.assertEqual(a.validate(definition()), definition())
        for change in ({"owner_node":NODE},{"subdir":"a/../b"},{"subdir":"/root"},
                       {"guest_path":"/mnt/../etc"},{"type":"lxc"},{"vmid":"01"},
                       {"startup_enabled":True,"desired_attached":False},
                       {"revision":True},{"subdir":"a\\b"}):
            with self.subTest(change=change), self.assertRaises(cm.ConfigError):
                a.validate(definition(**change))

    def test_conflicting_guest_paths(self):
        first = definition(type="lxc",guest_path="/mnt/data")
        second = definition(id=OTHER,type="lxc",guest_path="/mnt/data/sub",subdir="other")
        with self.assertRaises(cm.ConfigError):
            a.validate_collection([first,second])
        self.assertEqual(len(a.validate_collection([first,{**second,"guest_path":"/mnt/other"}])),2)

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
        self.assertIn("guest-instance-unbound-or-mismatch",row["findings"])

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
        observed=compare(obs=inventory(attachments=[attachment(type="lxc",guest_path="/mnt/data",
                                                                 mapping_matches=None)]))
        result=a.preview_import(observed,[desired()],[])
        self.assertEqual(result["attachments"],[definition(type="lxc",guest_path="/mnt/data")])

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


class DependencyReadiness(IdentityFixture):
    def report(self, records=None, obs=None, owners=None, eligible=(NODE,), shares=None):
        records = [] if records is None else records
        shares = [desired()] if shares is None else shares
        obs = compare(records=shares, obs=obs, eligible=eligible)
        obs["attachment_catalog"] = a.compare(records, shares, obs, owners or {}, eligible)
        return watcher.dependency_readiness(shares, obs, eligible)["nodes"]

    def test_legacy_configured_device_requires_share_without_startup(self):
        row = self.report(obs=inventory(attachments=[attachment(runtime="unknown")]))[0]
        self.assertEqual(row["required_attachments"], [
            {"id": AID, "evidence": ["observed-configured"]}])
        self.assertEqual(row["mount_readiness"], "matching")

    def test_detached_registration_does_not_require_mount(self):
        row = self.report(obs=inventory(attachments=[attachment(configured=False,
            recorded_attached=False, attached=False, runtime="unknown")]))[0]
        self.assertEqual(row["required_attachments"], [])
        self.assertTrue(row["startup_mount_requested"])

    def test_desired_attachment_follows_owner_without_remote_readiness(self):
        rows = self.report([definition()], inventory(attachments=[]),
                           {"102": ("pve02", "vm")}, {NODE, "pve02"})
        remote = next(r for r in rows if r["node"] == "pve02")
        self.assertEqual(remote["required_attachments"], [
            {"id": AID, "evidence": ["desired-attached"]}])
        self.assertEqual(remote["mount_readiness"], "unknown")
        self.assertIn("required-share-not-assigned", remote["findings"])

    def test_missing_mount_warns_without_mutating(self):
        from test_watcher import share
        row = self.report(obs=inventory(shares=[share(mount_state="absent", mounted=False)]))[0]
        self.assertEqual(row["mount_readiness"], "absent")
        self.assertIn("guest-filesystem-exposure-risk", row["findings"])

    def test_merge_evidence_for_same_attachment(self):
        row = self.report([definition()], owners={"102": (NODE, "vm")})[0]
        self.assertEqual(row["required_attachments"], [{"id": AID, "evidence":
            ["desired-attached", "observed-configured", "observed-runtime"]}])

    def test_unknown_owner_and_unverified_membership(self):
        rows = self.report([definition()], inventory(attachments=[]), eligible=None)
        unresolved = next(r for r in rows if r["node"] is None)
        self.assertIn("required-owner-unknown", unresolved["findings"])
        self.assertEqual(unresolved["mount_readiness"], "unknown")
        row = self.report(eligible=None)[0]
        self.assertIn("required-owner-membership-unverified", row["findings"])

    def test_no_share_definitions_does_not_claim_identity_verified(self):
        row = self.report(shares=[])[0]
        self.assertEqual(row["mount_readiness"], "unknown")
        self.assertIn("required-share-definition-missing", row["findings"])


if __name__=="__main__":
    unittest.main()
