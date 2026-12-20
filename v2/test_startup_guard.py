"""Read-only guard tests. No real systemd or Proxmox operations."""
import copy
import unittest
from pathlib import Path
from unittest.mock import patch

import config_manager as cm
import startup_guard as g
from test_watcher import SID, NODE, compare, desired, inventory, share

CLI = Path("/root/pve_share_manager.sh")


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.state = g.share_state(compare(), SID, NODE)
        self.unit = g.unit_name(SID)
        self.data = g.expected_unit(SID, "work", CLI)
        self.props = dict(Names=self.unit, LoadState="loaded", ActiveState="active",
                          SubState="exited", FragmentPath=str(g.UNIT_DIR / self.unit),
                          DropInPaths="", UnitFileState="enabled", NeedDaemonReload="no")

    def unit_check(self, data=None, **props):
        return g.inspect_unit(self.state, CLI,
                              read=lambda p: self.data if data is None else data,
                              show=lambda u: dict(self.props, **props))

    def test_live_layout(self):
        self.assertEqual(self.unit_check()["active_state"], "active")
        self.assertIn(b"ExecStart=/root/pve_share_manager.sh mount ", self.data)

    def test_nonmatching_unit(self):
        for data in (self.data + b"Also=other.service\n", self.data.replace(b"mount ", b"other ")):
            with self.assertRaisesRegex(cm.ConfigError, "unit-content-mismatch"):
                self.unit_check(data)

    def test_unit_properties_fail_closed(self):
        for props in (
            {"Names": self.unit + " alias.service"},
            {"LoadState": "masked"}, {"DropInPaths": "/etc/override.conf"},
            {"FragmentPath": "/run/systemd/system/" + self.unit},
            {"NeedDaemonReload": "yes"}, {"UnitFileState": "enabled-runtime"},
            {"ActiveState": "activating"}, {"SubState": "running"},
        ):
            with self.subTest(props=props), self.assertRaises(cm.ConfigError):
                self.unit_check(**props)

    def test_changed_unit(self):
        with self.assertRaisesRegex(cm.ConfigError, "unit-changed"):
            g.inspect_unit(self.state, CLI,
                           read=unittest.mock.Mock(side_effect=[self.data, b"changed"]),
                           show=lambda u: self.props)

    def test_invalid_id_path(self):
        for value in ("../bad", "--help", "a"*31):
            with self.assertRaises(cm.ConfigError):
                g.unit_name(value)
        with self.assertRaises(cm.ConfigError):
            g.expected_unit(SID, "work", Path("/tmp/unsafe cli"))

    def test_policy_drift_enable(self):
        state = g.share_state(compare(obs=inventory(shares=[
            share(service_enabled=False, unit_file_state="disabled")])), SID, NODE)
        self.assertEqual((state["current_startup"], state["desired_startup"]),
                         ("disabled", "enabled"))

    def test_policy_drift_disable(self):
        for policy in ("manual", "on-demand"):
            state = g.share_state(compare([desired(nodes={NODE: {"mount_policy": policy}})]),
                                  SID, NODE)
            self.assertEqual((state["current_startup"], state["desired_startup"]),
                             ("enabled", "disabled"))

    def test_reject_other_drift(self):
        for observed in (share(mount_state="absent", mounted=False),
                         share(mount_state="conflict", mounted=False),
                         share(nas_reachable=False), share(service_active="failed"),
                         share(unit_file_state="masked", service_enabled=False),
                         share(mount_point="/mnt/nas/other")):
            with self.subTest(observed=observed), self.assertRaises(cm.ConfigError):
                g.share_state(compare(obs=inventory(shares=[observed])), SID, NODE)

    def test_reject_unknown_and_unassigned(self):
        for result in (compare([desired(nodes={"other": {"mount_policy": "always"}})]), compare(eligible=None),
                       compare(obs=inventory(errors=["probe warning"])),
                       compare(obs=inventory(shares=[]))):
            with self.assertRaises(cm.ConfigError):
                g.share_state(result, SID, NODE)

    def test_readonly_inspection(self):
        with patch.object(g.os, "geteuid", return_value=0), \
             patch.object(cm, "check_standalone", return_value=NODE), \
             patch.object(g.watcher, "trusted_cli", return_value=CLI), \
             patch.object(g.watcher, "observe", return_value=compare()), \
             patch.object(g, "inspect_unit", return_value={"unit": self.unit}):
            result = g.inspect(SID)
        self.assertTrue(result["read_only"])
        self.assertFalse(result["executable"])
        self.assertEqual(result["disposition"], "consistent")

    def test_changed_observation_blocks(self):
        other = copy.deepcopy(compare())
        other["catalog_fingerprint"] = "changed"
        with patch.object(g.os, "geteuid", return_value=0), \
             patch.object(cm, "check_standalone", return_value=NODE), \
             patch.object(g.watcher, "trusted_cli", return_value=CLI), \
             patch.object(g.watcher, "observe", side_effect=[compare(), other]), \
             patch.object(g, "inspect_unit", return_value={"unit": self.unit}):
            with self.assertRaisesRegex(cm.ConfigError, "preconditions-changed"):
                g.inspect(SID)

    def test_nonroot_rejected(self):
        with patch.object(g.os, "geteuid", return_value=1000):
            with self.assertRaisesRegex(cm.ConfigError, "requires-root"):
                g.inspect(SID)


if __name__ == "__main__":
    unittest.main()
