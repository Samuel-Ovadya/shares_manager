"""Isolated preview planner and queue worker. No actual PVE or privileged effects."""
from contextlib import contextmanager
import datetime as dt
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

import config_manager as cm
import operation_queue as q
import queue_worker as w
from test_watcher import NOW, NODE, SID, OTHER, AID, desired, compare, inventory, share, attachment

WORKER = "d"*32
BOOT = "e"*32


class PlanTests(unittest.TestCase):
    def req(self, share_id=None):
        return q.prepare([desired()], NODE, share_id, now=NOW)

    def test_consistent_preview(self):
        p = w.plan(self.req(), compare())
        self.assertTrue(p["read_only"])
        self.assertEqual([r["disposition"] for r in p["items"]], ["consistent", "consistent"])
        self.assertTrue(all(not r["candidate_actions"] for r in p["items"]))

    def test_mount_drift_candidate_only(self):
        p = w.plan(self.req(), compare(obs=inventory(shares=[share(mount_state="absent", mounted=False)])))
        self.assertIn("mount-after-verification", p["items"][0]["candidate_actions"])
        self.assertEqual(p["items"][0]["disposition"], "review-required")

    def test_mount_conflict_blocks(self):
        p = w.plan(self.req(), compare(obs=inventory(shares=[share(mount_state="conflict", mounted=False)])))
        self.assertEqual(p["items"][0]["disposition"], "blocked")
        self.assertNotIn("mount-after-verification", p["items"][0]["candidate_actions"])

    def test_absent_registration_candidate_needs_provisioning(self):
        p = w.plan(self.req(), compare(obs=inventory(shares=[])))
        self.assertEqual(p["items"][0]["candidate_actions"], ["register-after-provisioning"])

    def test_unknown_registration_no_candidate(self):
        p = w.plan(self.req(), compare(obs=inventory(shares=[], errors=["warning"])))
        self.assertEqual(p["items"][0]["disposition"], "unknown")
        self.assertEqual(p["items"][0]["candidate_actions"], ["inspect-observation"])

    def test_manual_idle_no_mount(self):
        d = desired(nodes={NODE:{"mount_policy":"manual"}})
        req = q.prepare([d], NODE, now=NOW)
        p = w.plan(req, compare([d], inventory(shares=[share(mount_state="absent", mounted=False,
                                                            service_enabled=False)], attachments=[])))
        self.assertEqual(p["items"][0]["disposition"], "consistent")

    def test_manual_startup_drift_not_unmount(self):
        d = desired(nodes={NODE:{"mount_policy":"manual"}})
        req = q.prepare([d], NODE, now=NOW)
        p = w.plan(req, compare([d]))
        self.assertEqual(p["items"][0]["candidate_actions"], ["review-startup-only-disable"])

    def test_share_scope_excludes_other_resources(self):
        d2 = desired(id=OTHER, name="other", mount_point="/mnt/nas/other")
        req = q.prepare([desired(),d2], NODE, SID, now=NOW)
        p = w.plan(req, compare([desired(), d2]))
        self.assertTrue(all(x["share_id"] == SID for x in p["items"]))
        self.assertEqual(len(p["items"]), 2)

    def test_unknown_vm_runtime_never_repair(self):
        a = attachment(runtime="unknown", observed_guest_paths=None)
        p = w.plan(self.req(), compare(obs=inventory(attachments=[a])))
        self.assertEqual(p["items"][1]["disposition"], "unknown")
        self.assertEqual(p["items"][1]["candidate_actions"], ["inspect-observation"])

    def test_plan_digest_binding(self):
        req = self.req()
        p = w.plan(req, compare())
        p["warning_count"] = 1
        with self.assertRaisesRegex(cm.ConfigError, "digest-mismatch"):
            q.validate_plan(p, req)

    def test_wrong_catalog_refused(self):
        with self.assertRaisesRegex(cm.ConfigError, "configuration-changed"):
            w.plan(self.req(), compare([desired(revision=2)]))

    def test_size_bound(self):
        with patch.object(q, "MAX_PLAN_ITEMS", 1), self.assertRaisesRegex(cm.ConfigError, "preview-too-large"):
            w.plan(self.req(), compare())


class WorkerTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.now = NOW
        self.records = [desired()]
        self.locked = False
        self.store = q.Store(Path(t.name)/"share-manager"/"operations", NODE,
                             lambda: NODE, lambda: self.records, lambda: self.now)
        self.req = q.prepare(self.records, NODE, operation_id=OTHER, now=NOW)

    @contextmanager
    def open(self):
        self.assertFalse(self.locked)
        self.locked = True
        try:
            yield self.store
        finally:
            self.locked = False

    def observe(self, connectivity, vm):
        self.assertFalse(self.locked)
        self.assertTrue(connectivity)
        self.assertFalse(vm)
        self.assertEqual(self.store.read(OTHER)["state"]["status"], "running")
        return compare()

    def run_worker(self, observe=None):
        return w.consume_once(self.open, WORKER, BOOT, observe or self.observe)

    def test_success_claim_and_finish(self):
        self.store.enqueue(self.req)
        r = self.run_worker()
        state = r["operation"]["state"]
        self.assertTrue(r["processed"])
        self.assertEqual((state["status"], state["revision"]), ("succeeded", 3))
        self.assertTrue(state["result"]["read_only"])
        self.assertEqual(self.store.read(OTHER)["state"], state)

    def test_does_not_replay_success(self):
        self.store.enqueue(self.req)
        self.run_worker()
        self.assertFalse(self.run_worker(lambda *_: self.fail("replayed"))["processed"])

    def test_cancelled_legacy_ignored(self):
        self.store.enqueue(self.req)
        self.store.update(OTHER, 1, "cancelled")
        self.assertFalse(self.run_worker(lambda *_: self.fail("cancelled request"))["processed"])

    def test_expired_before_claim(self):
        self.store.enqueue(self.req)
        self.now += dt.timedelta(seconds=300)
        self.assertFalse(self.run_worker(lambda *_: self.fail("expired request"))["processed"])
        self.assertEqual(self.store.read(OTHER)["state"]["status"], "expired")

    def test_abandoned_claim_not_replayed(self):
        self.store.enqueue(self.req)
        self.store.claim(OTHER, 1, WORKER, BOOT)
        r = self.run_worker(lambda *_: self.fail("replayed abandoned claim"))
        self.assertEqual(r["abandoned"], 1)
        self.assertEqual(self.store.read(OTHER)["state"]["status"], "uncertain")

    def test_stale_catalog_blocks_without_probe(self):
        self.store.enqueue(self.req)
        self.records = [desired(revision=2)]
        r = self.run_worker(lambda *_: self.fail("stale request probed"))
        self.assertEqual(r["operation"]["state"]["result_code"], "configuration-changed")

    def test_catalog_changes_during_observation(self):
        self.store.enqueue(self.req)
        def changed(*_):
            self.records = [desired(revision=2)]
            return compare()
        r = self.run_worker(changed)
        self.assertEqual(r["operation"]["state"]["status"], "blocked")

    def test_observation_failure(self):
        self.store.enqueue(self.req)
        def fail(*_):
            raise cm.ConfigError("SECRET")
        r = self.run_worker(fail)
        self.assertEqual(r["operation"]["state"]["result_code"], "observation-unavailable")
        self.assertNotIn("SECRET", str(r))

    def test_expires_during_observation(self):
        self.store.enqueue(self.req)
        def late(*_):
            self.now += dt.timedelta(seconds=301)
            return compare()
        r = self.run_worker(late)
        self.assertEqual(r["operation"]["state"]["result_code"], "request-expired")

    def test_claim_mismatch_refused(self):
        self.store.enqueue(self.req)
        self.store.claim(OTHER, 1, WORKER, BOOT)
        with self.assertRaisesRegex(cm.ConfigError, "claim-conflict"):
            self.store.finish(OTHER, {}, "failed", "observation-unavailable")

    def test_running_not_cancellable(self):
        self.store.enqueue(self.req)
        self.store.claim(OTHER, 1, WORKER, BOOT)
        with self.assertRaisesRegex(cm.ConfigError, "invalid-transition"):
            self.store.update(OTHER, 2, "cancelled")

    def test_partial_queue_blocks_worker(self):
        self.store.enqueue(self.req)
        self.store.path(OTHER,"state").unlink()
        with self.assertRaisesRegex(cm.ConfigError, "queue-incomplete"):
            self.run_worker(lambda *_: self.fail("incomplete queue consumed"))

    def test_cluster_denied(self):
        with patch.object(w.os, "geteuid", return_value=0), \
             patch.object(w.cm, "check_standalone", side_effect=cm.ConfigError("cluster denied")):
            with self.assertRaises(cm.ConfigError):
                with w.production_store():
                    self.fail("cluster worker")

class LockRetryTests(unittest.TestCase):
    def test_busy_then_acquired(self):
        clock = [0.0]
        calls = []
        @contextmanager
        def lock(_):
            calls.append("enter")
            if len(calls) == 1:
                raise cm.ConfigError(w.LOCK_BUSY)
            try:
                yield
            finally:
                calls.append("exit")
        def sleep(seconds):
            clock[0] += seconds
        with patch.object(w.cm, "local_writer_lock", lock):
            with w.queue_lock(wait=1, clock=lambda: clock[0], sleep=sleep):
                calls.append("body")
        self.assertEqual(calls, ["enter", "enter", "body", "exit"])

    def test_bounded_busy(self):
        clock = [0.0]
        @contextmanager
        def lock(_):
            raise cm.ConfigError(w.LOCK_BUSY)
            yield
        def sleep(seconds):
            clock[0] += seconds
        with patch.object(w.cm, "local_writer_lock", lock), self.assertRaises(cm.ConfigError):
            with w.queue_lock(wait=.25, clock=lambda: clock[0], sleep=sleep):
                self.fail("acquired busy lock")
        self.assertAlmostEqual(clock[0], .25)

    def test_nonbusy_or_body_error_not_retried(self):
        calls = []
        @contextmanager
        def lock(_):
            calls.append(1)
            yield
        with patch.object(w.cm, "local_writer_lock", lock), self.assertRaises(cm.ConfigError):
            with w.queue_lock():
                raise cm.ConfigError(w.LOCK_BUSY)
        self.assertEqual(calls, [1])


if __name__ == "__main__":
    unittest.main(verbosity=2)
