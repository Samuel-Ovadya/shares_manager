import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import config_manager as cm
import cluster_catalog as cc
from test_config_manager import example, NODE


class ClusterCatalogTests(unittest.TestCase):
    def test_quorate_roster_includes_offline_member_but_no_unknown_nodes(self):
        members = {NODE: True, "pve02": False}
        s = cc.scope(lambda: (NODE, "clustered", set(members),
                              {"quorate": True, "nodes": members}))
        self.assertEqual(s.members, frozenset(members))
        record = example(nodes={NODE: {"mount_policy": "always"}, "pve02": {"mount_policy": "manual"}})
        self.assertEqual(cm.proposed_catalog([], record, 0, NODE, eligible_nodes=s.members), [record])
        with self.assertRaises(cm.ConfigError):
            cm.proposed_catalog([], record, 0, NODE)  # existing standalone boundary unchanged
        with self.assertRaises(cm.ConfigError):
            cm.proposed_catalog([], record, 0, NODE, eligible_nodes={NODE, "pve03"})

    def test_quorum_and_ambiguous_modes_fail_closed(self):
        for deployment in [(NODE, "clustered", None, {"quorate": False, "nodes": {NODE: True}}),
                           (NODE, "clustered-or-ambiguous", None, None),
                           (NODE, "clustered", {NODE}, {"quorate": True, "nodes": {NODE: False}})]:
            with self.subTest(deployment=deployment), self.assertRaises(cm.ConfigError):
                cc.scope(lambda: deployment)

    def test_same_catalog_path_and_cas(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Mirror production relative path; actual pmxcfs remains untouched.
            directory = Path(tmp) / "share-manager" / "shares"
            s = cc.Scope(NODE, "clustered", frozenset({NODE, "pve02"}))
            read = lambda: s
            record = example(nodes={NODE: {"mount_policy": "always"}, "pve02": {"mount_policy": "manual"}})
            cc.publish_locked(directory, record, 0, s, read)
            self.assertEqual(cm.read_json(directory / (record["id"]+".json")), record)
            updated = {**record, "revision": 2, "nodes": {NODE: {"mount_policy": "always"}, "pve02": {"mount_policy": "always"}}}
            cc.publish_locked(directory, updated, 1, s, read)
            with self.assertRaises(cm.ConfigError):
                cc.publish_locked(directory, updated, 1, s, read)
            self.assertEqual(cm.read_json(directory / (record["id"]+".json")), updated)

    def test_roster_change_before_rename_does_not_publish(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "share-manager" / "shares"
            s = cc.Scope(NODE, "clustered", frozenset({NODE, "pve02"}))
            changed = cc.Scope(NODE, "clustered", frozenset({NODE}))
            with self.assertRaises(cm.ConfigError):
                cc.publish_locked(directory, example(), 0, s, Mock(side_effect=[s,s,changed]))
            self.assertEqual(list(directory.iterdir()), [])
