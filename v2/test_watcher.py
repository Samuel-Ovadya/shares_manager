"""Isolated tests; no Proxmox node or privileged commands are used."""
import copy
import datetime as dt
import json
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import config_manager as cm
import watcher as w

SID, AID, OTHER = "a"*32, "b"*32, "c"*32
NODE = "pve01"
NOW = dt.datetime(2026, 12, 20, 12, 0, tzinfo=dt.timezone.utc)


def desired(**changes):
    d = {"schema_version": 1, "revision": 1, "id": SID, "name": "work",
         "server": "nas.test", "protocol": "smb", "credential_ref": SID,
         "mount_point": "/mnt/nas/work", "distribution": "selected-nodes",
         "default_mount_policy": "on-demand", "nodes": {NODE: {"mount_policy": "always"}}}
    d.update(changes)
    return d


def share(**changes):
    d = {"id": SID, "name": "work", "dsm_ip": "nas.test", "mount_point": "/mnt/nas/work",
         "mount_state": "matching", "mounted": True, "nas_reachable": True,
         "service_enabled": True, "unit_file_state": "enabled", "service_active": "active"}
    d.update(changes)
    return d


def attachment(**changes):
    d = {"id": AID, "share_id": SID, "type": "vm", "vmid": "102",
         "owner_node": NODE, "ownership": "local", "subdir": "", "guest_path": "", "guest_instance": "e"*64,
         "recorded_attached": True, "configured": True, "mapping_matches": True,
         "slot_conflict": False, "attached": True, "runtime": "matching",
         "observed_guest_paths": ["/mnt/nas/work"], "service_enabled": False,
         "unit_file_state": "not-found", "service_active": "inactive"}
    d.update(changes)
    return d


def inventory(**changes):
    d = {"ok": True, "exit_code": 0, "schema_version": 1, "node": NODE,
         "observed_at": NOW.isoformat(), "errors": [], "shares": [share()],
         "attachments": [attachment()]}
    d.update(changes)
    return d


def compare(records=None, obs=None, eligible=(NODE,), complete=True):
    return w.compare([desired()] if records is None else records,
                     inventory() if obs is None else obs, NODE, eligible,
                     complete, NOW)


class CompareTests(unittest.TestCase):
    def test_matching_no_drift(self):
        s = compare()
        self.assertEqual(s["shares"][0]["findings"], [])
        self.assertEqual(s["attachments"][0]["findings"], [])
        self.assertEqual(s["shares"][0]["credential_readiness"], "unknown")
        self.assertTrue(s["read_only"])

    def test_always_mount_drift(self):
        r = compare(obs=inventory(shares=[share(mount_state="absent", mounted=False)]))
        self.assertIn("mount-drift", r["shares"][0]["findings"])

    def test_startup_drift(self):
        r = compare(obs=inventory(shares=[share(service_enabled=False)]))
        self.assertIn("startup-policy-drift", r["shares"][0]["findings"])

    def test_idle_manual_and_on_demand(self):
        for policy in ("manual", "on-demand"):
            for mounted in (True, False):
                with self.subTest(policy=policy, mounted=mounted):
                    r = compare([desired(nodes={NODE: {"mount_policy": policy}})],
                                inventory(shares=[share(mount_state="matching" if mounted else "absent",
                                           mounted=mounted, service_enabled=False)], attachments=[]))
                    self.assertEqual(r["shares"][0]["findings"], [])

    def test_manual_unconditional_startup_is_drift(self):
        r = compare([desired(nodes={NODE: {"mount_policy": "manual"}})])
        self.assertIn("startup-policy-drift", r["shares"][0]["findings"])

    def test_registration_absence(self):
        self.assertEqual(compare(obs=inventory(shares=[]))["shares"][0]["findings"],
                         ["missing-registration"])

    def test_incomplete_absence(self):
        for raw, complete in [(inventory(shares=[], errors=["warning"]), True),
                              (inventory(shares=[]), False)]:
            self.assertEqual(compare(obs=raw, complete=complete)["shares"][0]["findings"],
                             ["unknown-registration"])

    def test_positive_observation_survives_warning(self):
        r = compare(obs=inventory(errors=["Probe unavailable: qm guest exec 110"]))
        self.assertEqual(r["shares"][0]["findings"], [])
        self.assertEqual(r["warning_count"], 1)
        self.assertFalse(r["inventory_complete_for_absence"])

    def test_identity_conflict(self):
        self.assertIn("identity-conflict", compare(obs=inventory(shares=[share(dsm_ip="other.test")]))
                      ["shares"][0]["findings"])

    def test_other_id_conflicting_path(self):
        r = compare(obs=inventory(shares=[share(id=OTHER)]))
        self.assertIn("identity-conflict", r["shares"][0]["findings"])

    def test_mount_conflict(self):
        r = compare(obs=inventory(shares=[share(mount_state="conflict", mounted=False)]))
        self.assertIn("mount-conflict", r["shares"][0]["findings"])

    def test_unknown_not_absent(self):
        r = compare(obs=inventory(shares=[share(mount_state="unknown", mounted=None,
                                                service_enabled=None)]))
        self.assertEqual(r["shares"][0]["findings"], ["unknown-mount", "unknown-startup-policy"])

    def test_nas_unreachable_not_mount_drift(self):
        r = compare(obs=inventory(shares=[share(nas_reachable=False)]))
        self.assertEqual(r["shares"][0]["findings"], ["nas-unreachable"])

    def test_unassigned(self):
        r = compare([desired(nodes={"pve02": {"mount_policy": "always"}})])
        self.assertEqual(r["shares"][0]["findings"], ["unexpected-local-registration"])
        self.assertIn("dependency-inconsistency", r["attachments"][0]["findings"])

    def test_unknown_cluster_eligibility(self):
        r = compare(eligible=None)
        self.assertEqual(r["shares"][0]["assignment"], "unknown")
        self.assertIsNone(r["shares"][0]["mount_policy"])

    def test_all_eligible_policy(self):
        r = compare([desired(distribution="all-eligible-nodes", nodes={})])
        self.assertEqual(r["shares"][0]["mount_policy"], "on-demand")

    def test_unmanaged_legacy(self):
        r = compare([], inventory(shares=[share(id="legacy")], attachments=[]))
        self.assertEqual(r["shares"][0]["findings"], ["unmanaged-local-share"])

    def test_detached_unknown_runtime(self):
        r = compare(obs=inventory(attachments=[attachment(recorded_attached=False, configured=False,
                    attached=False, runtime="unknown", mapping_matches=None,
                    observed_guest_paths=None)]))
        self.assertEqual(r["attachments"][0]["findings"], ["unknown-guest-runtime"])

    def test_remote_owner(self):
        r = compare(obs=inventory(attachments=[attachment(owner_node="pve02", ownership="remote",
                    configured=None, mapping_matches=None, slot_conflict=None, attached=None,
                    runtime="unknown", observed_guest_paths=None, service_enabled=None,
                    unit_file_state=None, service_active=None)]))
        self.assertEqual(r["attachments"][0]["findings"], [])

    def test_mapping_mismatch(self):
        r = compare(obs=inventory(attachments=[attachment(mapping_matches=False, attached=False)]))
        self.assertIn("attachment-conflict", r["attachments"][0]["findings"])

    def test_unknown_owner(self):
        a = attachment(owner_node=None, ownership="unknown", configured=None, mapping_matches=None,
                       slot_conflict=None, attached=None, runtime="unknown", observed_guest_paths=None,
                       service_enabled=None, unit_file_state=None, service_active=None)
        self.assertEqual(compare(obs=inventory(attachments=[a]))["attachments"][0]["findings"],
                         ["unknown-owner"])

    def test_no_secret_forwarding(self):
        r = compare(obs=inventory(shares=[share(password="SECRET")], errors=["SECRET"]))
        self.assertNotIn("SECRET", json.dumps(r))

    def test_catalog_fingerprint_order(self):
        other = desired(id=OTHER, name="other", mount_point="/mnt/nas/other")
        self.assertEqual(w.fingerprint([desired(), other]), w.fingerprint([other, desired()]))

    def test_reject_duplicate_observation(self):
        with self.assertRaises(cm.ConfigError):
            compare(obs=inventory(shares=[share(), share()]))

    def test_stale_and_future_observation(self):
        for delta in (-91, 6):
            with self.assertRaises(cm.ConfigError):
                compare(obs=inventory(observed_at=(NOW+dt.timedelta(seconds=delta)).isoformat()))

    def test_failed_wrong_node_invalid_schema(self):
        for changes in ({"ok": False}, {"node": "other"}, {"schema_version": True},
                        {"exit_code": 2}, {"errors": ["x", 2]}):
            with self.subTest(changes=changes), self.assertRaises(cm.ConfigError):
                compare(obs=inventory(**changes))

    def test_bad_mount_observation(self):
        for row in (share(mounted="true"), share(mounted=False), share(mount_state=[])):
            with self.subTest(row=row), self.assertRaises(cm.ConfigError):
                compare(obs=inventory(shares=[row]))

    def test_remote_positive_observation_rejected(self):
        with self.assertRaises(cm.ConfigError):
            compare(obs=inventory(attachments=[attachment(ownership="remote", owner_node="pve02")]))

    def test_pure_function_does_not_mutate_input(self):
        d, raw = [desired()], inventory()
        original = copy.deepcopy((d, raw))
        with patch.object(w.subprocess, "Popen", side_effect=AssertionError("mutation")):
            compare(d, raw)
        self.assertEqual((d, raw), original)


class ClusterMembershipTests(unittest.TestCase):
    def sample(self, quorate=1):
        return {"nodename": NODE, "version": 6,
                "cluster": {"name": "cluster", "version": 2, "nodes": 2, "quorate": quorate},
                "nodelist": {NODE: {"id": 1, "online": 1, "ip": "192.0.2.1"},
                             "pve02": {"id": 2, "online": 0}}}

    def test_membership_keeps_offline_node_and_omits_ip(self):
        self.assertEqual(w.cluster_members(self.sample()),
                         {"quorate": True, "nodes": {NODE: True, "pve02": False}})

    def test_no_quorum_is_distinct(self):
        self.assertFalse(w.cluster_members(self.sample(0))["quorate"])

    def test_invalid_membership(self):
        for change in ("count", "duplicate_id", "absent_local", "boolean_online", "quorum"):
            with self.subTest(change=change):
                d = self.sample()
                if change == "count":
                    d["cluster"]["nodes"] = 3
                elif change == "duplicate_id":
                    d["nodelist"]["pve02"]["id"] = 1
                elif change == "absent_local":
                    d["nodelist"]["pve03"] = d["nodelist"].pop(NODE)
                elif change == "boolean_online":
                    d["nodelist"][NODE]["online"] = True
                else:
                    d["cluster"]["quorate"] = 2
                with self.assertRaises(cm.ConfigError):
                    w.cluster_members(d)

    def test_deployment_modes(self):
        mountinfo = "1 2 0:1 / /etc/pve rw - fuse /dev/fuse rw\n"
        for members, expected in (
            (self.sample(), ("clustered", {NODE, "pve02"})),
            (self.sample(0), ("clustered", None)),
            ({"nodename": NODE, "version": 0}, ("clustered-or-ambiguous", None)),
        ):
            with self.subTest(expected=expected), \
                 patch.object(w.cm, "read_json", return_value=members), \
                 patch.object(w.os.path, "lexists", return_value=True), \
                 patch("builtins.open", return_value=io.StringIO(mountinfo)):
                node, mode, eligible, _ = w.deployment()
                self.assertEqual((node, mode, eligible), (NODE, *expected))

    def test_standalone_still_verified(self):
        with patch.object(w.cm, "read_json", return_value={"nodename": NODE, "version": 0}), \
             patch.object(w.os.path, "lexists", return_value=False), \
             patch("builtins.open", return_value=io.StringIO("1 2 0:1 / /etc/pve rw - fuse /dev/fuse rw\n")):
            self.assertEqual(w.deployment(), (NODE, "standalone", {NODE}, None))

    def test_cluster_observation_is_read_only(self):
        membership = w.cluster_members(self.sample())
        with patch.object(w.os, "geteuid", return_value=0), \
             patch.object(w, "deployment", return_value=(NODE, "clustered", {NODE, "pve02"}, membership)), \
             patch.object(w.cm, "list_definitions", return_value=[desired()]), \
             patch.object(w.attachment_manager, "list_definitions", return_value=[]), \
             patch.object(w, "registration_manifest", return_value={SID: ()}), \
             patch.object(w, "trusted_cli", return_value=Path("/test")), \
             patch.object(w, "run_inventory", return_value=inventory()), \
             patch.object(w.credential_guard, "readiness", return_value="provisioned"), \
             patch.object(w, "utcnow", return_value=NOW):
            r = w.observe()
        self.assertTrue(r["read_only"])
        self.assertEqual(r["membership"], membership)
        self.assertEqual(r["shares"][0]["credential_readiness"], "provisioned")
        self.assertEqual(r["shares"][0]["migration_readiness"], "not-validated")
        self.assertTrue(r["share_dependencies"]["read_only"])
        self.assertEqual(r["share_dependencies"]["nodes"][0]["mount_readiness"], "matching")


class ObserverTests(unittest.TestCase):
    def test_catalog_race(self):
        with patch.object(w.os, "geteuid", return_value=0), \
             patch.object(w, "deployment", return_value=(NODE, "standalone", {NODE}, None)), \
             patch.object(w.cm, "list_definitions", side_effect=[[desired()], [desired(revision=2)]]), \
             patch.object(w, "registration_manifest", return_value={}), \
             patch.object(w, "trusted_cli", return_value=Path("/test")), \
             patch.object(w, "run_inventory", return_value=inventory()):
            with self.assertRaisesRegex(cm.ConfigError, "catalog-changed"):
                w.observe()

    def test_nonroot_rejected(self):
        with patch.object(w.os, "geteuid", return_value=1000), self.assertRaises(cm.ConfigError):
            w.observe()

    def test_manifest_incomplete(self):
        with patch.object(w.os, "geteuid", return_value=0), \
             patch.object(w, "deployment", return_value=(NODE, "standalone", {NODE}, None)), \
             patch.object(w.cm, "list_definitions", return_value=[desired()]), \
             patch.object(w, "registration_manifest", return_value=None), \
             patch.object(w, "trusted_cli", return_value=Path("/test")), \
             patch.object(w, "run_inventory", return_value=inventory(shares=[])), \
             patch.object(w, "utcnow", return_value=NOW):
            self.assertEqual(w.observe()["shares"][0]["findings"], ["unknown-registration"])

    def script(self, body):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name)/"cli"
        path.write_text("#!/bin/sh\n"+body)
        path.chmod(0o700)
        return path

    def test_fixed_argv(self):
        path = self.script("""printf '{"args":"%s"}' "$*"\n""")
        self.assertEqual(w.run_inventory(path, True, True)["args"],
                         "--json status --check-connectivity --probe-vms")

    def test_timeout(self):
        path = self.script("sleep 30\n")
        with self.assertRaisesRegex(cm.ConfigError, "timeout"):
            w.run_inventory(path, timeout=0.1)

    def test_output_limit(self):
        path = self.script("head -c 65536 /dev/zero\n")
        with patch.object(w, "MAX_OUTPUT", 1024), self.assertRaisesRegex(cm.ConfigError, "too-large"):
            w.run_inventory(path)

    def test_nonzero_exit(self):
        path = self.script("exit 1\n")
        with self.assertRaisesRegex(cm.ConfigError, "command-failed"):
            w.run_inventory(path)


if __name__ == "__main__":
    unittest.main(verbosity=2)
