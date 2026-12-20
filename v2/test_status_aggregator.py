"""Isolated aggregation contract; no remote network, guest or root operations."""
import datetime as dt
import unittest
from unittest.mock import patch

import status_aggregator as agg
import watcher_service as service
from test_watcher import NODE, NOW, compare
import attachment_manager as am


def snapshot(node=NODE, mode="standalone", membership=None, **changes):
    obs = compare()
    obs.update(node=node, mode=mode, membership=membership,
               attachment_catalog={"fingerprint": am.fingerprint([])})
    # Remote test node has no local attachment evidence.
    if node != NODE:
        obs["attachments"] = []
    obs.update(changes)
    state = service.new_state(10, 30, False, NOW)
    service.attempt(state, False, lambda *_: obs, lambda: NOW)
    return state


CATALOG = compare()["catalog_fingerprint"]
ATTACHMENTS = am.fingerprint([])
STANDALONE = (NODE, "standalone", {NODE}, None)
MEMBERS = {"quorate": True, "nodes": {NODE: True, "pve02": True, "pve03": False}}
CLUSTER = (NODE, "clustered", set(MEMBERS["nodes"]), MEMBERS)


def aggregate(snapshots, deployment=STANDALONE, now=NOW):
    return agg.aggregate(deployment, CATALOG, ATTACHMENTS, snapshots, now)


class AggregationTests(unittest.TestCase):
    def test_fresh_standalone(self):
        r = aggregate({NODE: snapshot()})
        self.assertEqual(r["current_node_count"], 1)
        self.assertTrue(r["read_only"])
        self.assertEqual(r["nodes"][0]["last_observation"]["shares"][0]["mount_state"], "matching")

    def test_missing_and_offline_nodes_not_current(self):
        r = aggregate({NODE: snapshot(mode="clustered", membership=MEMBERS)}, CLUSTER)
        self.assertEqual(r["expected_node_count"], 3)
        self.assertEqual(r["current_node_count"], 1)
        by = {n["node"]: n for n in r["nodes"]}
        self.assertEqual(by["pve02"]["health"], "missing")
        self.assertFalse(by["pve03"]["member_online"])
        self.assertIsNone(by["pve03"]["last_observation"])

    def test_remote_fresh_with_own_observations(self):
        r = aggregate({NODE: snapshot(mode="clustered", membership=MEMBERS),
                       "pve02": snapshot("pve02", "clustered", MEMBERS)}, CLUSTER)
        self.assertEqual(r["current_node_count"], 2)
        self.assertEqual(r["nodes"][1]["last_observation"]["attachments"], [])

    def test_stale_degraded_and_clock_uncertain(self):
        for seconds, error, health in [(31, None, "stale"), (1, "error", "degraded"),
                                        (-6, None, "clock-uncertain")]:
            st = snapshot()
            st["base"]["last_error"] = error
            row = aggregate({NODE: st}, now=NOW+dt.timedelta(seconds=seconds))["nodes"][0]
            self.assertEqual(row["health"], health)
            self.assertFalse(row["current"])

    def test_catalog_mismatch_is_not_current(self):
        for changes in ({"catalog_fingerprint": "other"},
                        {"attachment_catalog": {"fingerprint": "other"}}):
            row = aggregate({NODE: snapshot(**changes)})["nodes"][0]
            self.assertFalse(row["catalog_matches"])
            self.assertFalse(row["current"])

    def test_mismatched_membership_and_no_quorum(self):
        row = aggregate({NODE: snapshot(mode="clustered", membership=None)}, CLUSTER)["nodes"][0]
        self.assertFalse(row["membership_matches"])
        nonquorate = {**MEMBERS, "quorate": False}
        r = aggregate({NODE: snapshot(mode="clustered", membership=nonquorate)},
                      (NODE, "clustered", None, nonquorate))
        self.assertFalse(r["roster_verified"])
        self.assertIsNone(r["expected_node_count"])
        self.assertEqual(r["current_node_count"], 0)

    def test_wrong_node_or_invalid_snapshot_rejected(self):
        for value in (snapshot("pve02"), {"bad": "data"}, snapshot(warning_count=True)):
            row = aggregate({NODE: value})["nodes"][0]
            self.assertEqual(row["health"], "invalid")
            self.assertIsNone(row["last_observation"])

    def test_unknown_node_input_rejected(self):
        with self.assertRaises(agg.cm.ConfigError):
            aggregate({"pve02": snapshot("pve02")})

    def test_ignored_unknown_fields(self):
        st = snapshot(secret="ignored")
        st["base"]["last_success"]["shares"][0]["observed"]["secret"] = "ignored"
        self.assertNotIn("ignored", str(aggregate({NODE: st})))

    def test_local_collect_keeps_missing_snapshot_missing(self):
        with patch.object(agg.os, "geteuid", return_value=0), \
             patch.object(agg.watcher, "deployment", return_value=STANDALONE), \
             patch.object(agg, "catalog_identity", return_value=(CATALOG, ATTACHMENTS)), \
             patch.object(service, "runtime_fd", side_effect=FileNotFoundError):
            row = agg.collect()["nodes"][0]
        self.assertEqual(row["health"], "missing")
        self.assertFalse(row["current"])

    def test_invalid_local_snapshot_not_missing(self):
        with patch.object(agg.os, "geteuid", return_value=0), \
             patch.object(agg.watcher, "deployment", return_value=STANDALONE), \
             patch.object(agg, "catalog_identity", return_value=(CATALOG, ATTACHMENTS)), \
             patch.object(service, "runtime_fd", side_effect=agg.cm.ConfigError("unsafe")):
            self.assertEqual(agg.collect()["nodes"][0]["health"], "invalid")

    def test_fresh_collect_no_daemon_read_or_write(self):
        with patch.object(agg.os, "geteuid", return_value=0), \
             patch.object(agg.watcher, "deployment", return_value=STANDALONE), \
             patch.object(agg.watcher, "utcnow", return_value=NOW), \
             patch.object(agg, "catalog_identity", return_value=(CATALOG, ATTACHMENTS)), \
             patch.object(service, "new_state", return_value=snapshot()), \
             patch.object(service, "attempt", return_value=True), \
             patch.object(service, "runtime_fd", side_effect=AssertionError("unexpected daemon read")), \
             patch.object(service, "atomic_publish", side_effect=AssertionError("unexpected write")):
            self.assertEqual(agg.collect(True)["current_node_count"], 1)

    def test_changed_context_rejected(self):
        with patch.object(agg.os, "geteuid", return_value=0), \
             patch.object(agg.watcher, "deployment", side_effect=[STANDALONE, CLUSTER]), \
             patch.object(agg, "catalog_identity", return_value=(CATALOG, ATTACHMENTS)), \
             patch.object(service, "runtime_fd", side_effect=FileNotFoundError):
            with self.assertRaisesRegex(agg.cm.ConfigError, "context-changed"):
                agg.collect()


if __name__ == "__main__":
    unittest.main()
