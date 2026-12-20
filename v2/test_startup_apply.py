"""Queue/apply tests with fake catalog, clock, locks, systemd and observations."""
from contextlib import contextmanager
import copy
import datetime as dt
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import config_manager as cm
import operation_queue as q
import queue_worker as worker
import startup_apply as a
import startup_guard as g
from test_watcher import SID, NODE, NOW, compare, desired, inventory, share

W, B = "c"*32, "d"*32


def snapshot(obs):
    state = g.share_state(obs, SID, NODE)
    return {"ok": True, "schema_version": 1, "read_only": True, "executable": False,
            "state": state, "unit": {"unit": g.unit_name(SID), "unit_sha256": "a"*64,
            "active_state": "active", "sub_state": "exited"},
            "disposition": "consistent" if state["desired_startup"] == state["current_startup"]
            else "startup-policy-drift"}


class ActionTests(unittest.TestCase):
    @contextmanager
    def lock(self, path):
        self.held.append(path)
        try:
            yield
        finally:
            self.held.pop()

    def setUp(self):
        self.held = []
        self.addCleanup(patch.stopall)
        patch.object(a.os, "geteuid", return_value=0).start()

    def test_unverified_cli_blocks(self):
        before = snapshot(compare())
        change = Mock()
        r = a.execute(before, NODE, SID, Mock(), Mock(return_value=before), change,
                      self.lock, check_cli=Mock(side_effect=cm.ConfigError("old-cli")))
        self.assertEqual(r[:2], ("blocked", "startup-preconditions-failed"))
        change.assert_not_called()

    def test_reviewed_cli_digest(self):
        import hashlib
        path = Path(__file__).resolve().parent / "pve_share_manager.sh"
        self.assertIn(hashlib.sha256(path.read_bytes()).hexdigest(), a.LOCK_COMPATIBLE_CLI)

    def test_fixed_argv(self):
        with patch.object(a.subprocess, "run") as run:
            for value, command in (("enabled", "enable"), ("disabled", "disable")):
                a.set_policy(g.unit_name(SID), value)
                self.assertEqual(run.call_args.args[0], ["/usr/bin/systemctl", command, g.unit_name(SID)])
            with self.assertRaises(cm.ConfigError):
                a.set_policy("other.service", "enabled")

    def test_both_directions(self):
        for desired_policy, current in (("always", "disabled"), ("manual", "enabled")):
            with self.subTest(policy=desired_policy):
                rec = desired(nodes={NODE: {"mount_policy": desired_policy}})
                obs = compare([rec], inventory(shares=[share(unit_file_state=current,
                                                             service_enabled=current=="enabled")]))
                before = snapshot(obs)
                after = copy.deepcopy(before)
                after["state"]["current_startup"] = before["state"]["desired_startup"]
                after["disposition"] = "consistent"
                def change(unit, target):
                    self.assertEqual(tuple(self.held), a.LOCKS)
                    self.assertEqual((unit, target), (g.unit_name(SID), after["state"]["current_startup"]))
                result = a.execute(before, NODE, SID, lambda: None, Mock(side_effect=[before, after]),
                                   change, self.lock, check_cli=lambda: None)
                self.assertEqual(result[:2], ("succeeded", "startup-policy-reconciled"))
                self.assertTrue(result[2]["changed"])
                self.assertFalse(self.held)

    def test_noop(self):
        before = snapshot(compare())
        change = Mock()
        r = a.execute(before, NODE, SID, Mock(), Mock(return_value=before), change, self.lock, check_cli=lambda: None)
        self.assertEqual(r[:2], ("succeeded", "startup-already-consistent"))
        change.assert_not_called()

    def test_changed_or_expired_preconditions(self):
        before = snapshot(compare())
        change = Mock()
        for inspect, approve in ((Mock(return_value=snapshot(compare([desired(revision=2)]))), Mock()),
                                 (Mock(return_value=before), Mock(side_effect=cm.ConfigError("expired")))):
            r = a.execute(before, NODE, SID, approve, inspect, change, self.lock, check_cli=lambda: None)
            self.assertEqual(r[:2], ("blocked", "startup-preconditions-failed"))
        change.assert_not_called()

    def test_postcondition_and_command_failure_uncertain(self):
        before = snapshot(compare(obs=inventory(shares=[share(unit_file_state="disabled",service_enabled=False)])))
        for change in (Mock(), Mock(side_effect=OSError("failure"))):
            r = a.execute(before, NODE, SID, Mock(), Mock(return_value=before), change, self.lock, check_cli=lambda: None)
            self.assertEqual(r, ("uncertain", "startup-outcome-uncertain", None))
            change.assert_called_once()


class QueueTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.now = NOW
        self.catalog = [desired()]
        self.store = q.Store(Path(temp.name)/"share-manager"/"operations", NODE,
                             lambda: NODE, lambda: self.catalog, lambda: self.now)
        req = q.prepare(self.catalog, NODE, now=self.now)
        self.store.enqueue(req)
        claimed = self.store.claim(req["operation_id"], 1, W, B)
        self.store.finish(req["operation_id"], claimed["state"]["claim"], "succeeded", "preview-generated",
                          worker.plan(req, compare()))
        self.preview = req
        self.snap = snapshot(compare())
        self.req = self.store.prepare_apply(req["operation_id"], self.snap)

    @contextmanager
    def open(self):
        yield self.store

    def approve(self):
        return self.store.enqueue(self.req, q.digest(self.req))

    def test_approval_required(self):
        for token in (None, "0"*64):
            with self.assertRaisesRegex(cm.ConfigError, "explicit-approval-required"):
                self.store.enqueue(self.req, token)
        self.assertEqual(self.approve()["state"]["status"], "queued")
        self.assertTrue(self.approve()["deduplicated"])

    def test_tampered_snapshot(self):
        req = copy.deepcopy(self.req)
        req["approval"]["snapshot"]["state"]["desired_startup"] = "disabled"
        with self.assertRaises(cm.ConfigError):
            q.validate_request(req)
        req = copy.deepcopy(self.req)
        req["approval"]["preview_digest"] = "0"*64
        with self.assertRaisesRegex(cm.ConfigError, "preview-binding"):
            self.store.enqueue(req, q.digest(req))

    def test_mismatched_preview_candidate(self):
        snap = snapshot(compare(obs=inventory(shares=[share(unit_file_state="disabled",service_enabled=False)])))
        with self.assertRaisesRegex(cm.ConfigError, "preview-state-mismatch"):
            self.store.prepare_apply(self.preview["operation_id"], snap)

    def test_startup_drift_preview_and_approved_result(self):
        obs = compare(obs=inventory(shares=[share(unit_file_state="disabled",service_enabled=False)]))
        req = q.prepare(self.catalog, NODE, now=self.now)
        self.store.enqueue(req)
        claim = self.store.claim(req["operation_id"], 1, W, B)["state"]["claim"]
        self.store.finish(req["operation_id"], claim, "succeeded", "preview-generated",
                          worker.plan(req, obs))
        self.req = self.store.prepare_apply(req["operation_id"], snapshot(obs))
        self.approve()
        def apply(snap, node, sid, approval):
            approval()
            return "succeeded", "startup-policy-reconciled", a.result_for(snap)
        result = worker.consume_once(self.open, W, B, apply_startup=apply)["operation"]["state"]
        self.assertEqual(result["result_code"], "startup-policy-reconciled")
        self.assertTrue(result["result"]["changed"])

    def test_expired_preview(self):
        self.now += dt.timedelta(seconds=301)
        with self.assertRaisesRegex(cm.ConfigError, "preview-expired"):
            self.store.prepare_apply(self.preview["operation_id"], self.snap)

    def test_worker_persisted_noop(self):
        self.approve()
        def apply(snap, node, sid, approval):
            approval()
            return "succeeded", "startup-already-consistent", a.result_for(snap)
        r = worker.consume_once(self.open, W, B, apply_startup=apply)
        self.assertEqual(r["operation"]["state"]["result_code"], "startup-already-consistent")
        self.assertFalse(worker.consume_once(self.open, W, B)["processed"])

    def test_worker_expiry_after_effect_can_be_reported(self):
        self.approve()
        def apply(snap, node, sid, approval):
            approval()
            self.now += dt.timedelta(seconds=301)
            return "succeeded", "startup-already-consistent", a.result_for(snap)
        r = worker.consume_once(self.open, W, B, apply_startup=apply)
        self.assertEqual(r["operation"]["state"]["status"], "succeeded")

    def test_changed_catalog_blocks_before_effect(self):
        self.approve()
        self.catalog = [desired(revision=2)]
        def apply(snap, node, sid, approval):
            with self.assertRaises(cm.ConfigError):
                approval()
            return "blocked", "startup-preconditions-failed", None
        r = worker.consume_once(self.open, W, B, apply_startup=apply)
        self.assertEqual(r["operation"]["state"]["status"], "blocked")

    def test_abandoned_apply_not_replayed(self):
        rec = self.approve()
        self.store.claim(self.req["operation_id"], rec["state"]["revision"], W, B)
        action = Mock()
        r = worker.consume_once(self.open, W, B, apply_startup=action)
        self.assertEqual(r["abandoned"], 1)
        action.assert_not_called()
        self.assertEqual(self.store.read(self.req["operation_id"])["state"]["status"], "uncertain")


if __name__ == "__main__":
    unittest.main()
