"""Isolated scheduler, snapshot, and freshness regressions."""
import datetime as dt
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import config_manager as cm
import watcher_service as s
from test_watcher import NOW, compare, desired


def observed(**changes):
    r = compare()
    r.update(changes)
    return r


def state(probe=False):
    return s.new_state(10, 30, probe, NOW)


class StateTests(unittest.TestCase):
    def test_startup_unknown(self):
        v = s.status_view(state(), NOW)
        self.assertEqual(v["freshness"]["base"]["state"], "unknown")
        self.assertEqual(v["freshness"]["extended"]["state"], "unknown")
        self.assertFalse(v["extended_catalog_matches_base"])

    def test_extended_also_updates_base(self):
        st = state()
        calls = []
        self.assertTrue(s.attempt(st, True, lambda *a: (calls.append(a), observed())[1], lambda: NOW))
        self.assertEqual(calls, [(True, False)])
        self.assertEqual(st["base"]["last_success"], st["extended"]["last_success"])
        self.assertTrue(s.status_view(st, NOW)["extended_catalog_matches_base"])

    def test_explicit_vm_opt_in(self):
        st = state(True)
        calls = []
        for extended in (False, True):
            s.attempt(st, extended, lambda *a: (calls.append(a), observed())[1], lambda: NOW)
        self.assertEqual(calls, [(False, False), (True, True)])

    def test_base_does_not_refresh_or_erase_extended(self):
        st = state(True)
        s.attempt(st, True, lambda *_: observed(), lambda: NOW)
        t = NOW+dt.timedelta(seconds=12)
        later = observed(observed_at=t.isoformat())
        s.attempt(st, False, lambda *_: later, lambda: t)
        view = s.status_view(st, t)
        self.assertEqual(view["freshness"]["base"]["age_seconds"], 0)
        self.assertEqual(view["freshness"]["extended"]["age_seconds"], 12)
        self.assertEqual(st["extended"]["last_success"]["observed_at"], NOW.isoformat())

    def test_catalog_change_does_not_merge_extended(self):
        st = state()
        s.attempt(st, True, lambda *_: observed(), lambda: NOW)
        s.attempt(st, False, lambda *_: compare([desired(revision=2)]), lambda: NOW)
        self.assertFalse(s.status_view(st, NOW)["extended_catalog_matches_base"])

    def test_failure_preserves_last_success(self):
        st = state()
        s.attempt(st, True, lambda *_: observed(), lambda: NOW)
        t = NOW+dt.timedelta(seconds=10)
        with patch.object(s.watcher, "observe", side_effect=cm.ConfigError("SECRET")) as fail:
            self.assertFalse(s.attempt(st, False, fail, lambda: t))
        v = s.status_view(st, t)
        self.assertEqual(v["freshness"]["base"]["state"], "degraded")
        self.assertEqual(v["freshness"]["extended"]["state"], "fresh")
        self.assertNotIn("SECRET", json.dumps(v))
        self.assertEqual(v["base"]["last_success"]["observed_at"], NOW.isoformat())

    def test_failed_extended_marks_both_degraded(self):
        st = state()
        s.attempt(st, True, lambda *_: observed(), lambda: NOW)
        with patch.object(s.watcher, "observe", side_effect=OSError) as fail:
            s.attempt(st, True, fail, lambda: NOW)
        v = s.status_view(st, NOW)
        self.assertEqual(v["freshness"]["base"]["state"], "degraded")
        self.assertEqual(v["freshness"]["extended"]["state"], "degraded")

    def test_stale_read_after_daemon_stops(self):
        st = state()
        s.attempt(st, True, lambda *_: observed(), lambda: NOW)
        v = s.status_view(st, NOW+dt.timedelta(seconds=91))
        self.assertEqual(v["freshness"]["base"]["state"], "stale")
        self.assertEqual(v["freshness"]["extended"]["state"], "stale")

    def test_clock_uncertain(self):
        st = state()
        s.attempt(st, True, lambda *_: observed(), lambda: NOW)
        v = s.status_view(st, NOW-dt.timedelta(seconds=8))
        self.assertEqual(v["freshness"]["base"]["state"], "clock-uncertain")

    def test_invalid_result_is_not_success(self):
        st = state()
        self.assertFalse(s.attempt(st, False, lambda *_: {"ok": False}, lambda: NOW))
        self.assertIsNone(st["base"]["last_success"])


class SchedulerTests(unittest.TestCase):
    def test_fixed_delay_and_nonoverlap(self):
        now = [0]
        calls = []
        publishes = []
        def poll(_state, extended):
            calls.append((now[0], extended))
            now[0] += 2
            if len(calls) >= 5:
                raise StopIteration
            return True
        def sleep(seconds):
            self.assertGreater(seconds, 0)
            now[0] += seconds
        with self.assertRaises(StopIteration):
            s.run_loop(state(), lambda x: publishes.append(x["read_only"]),
                       poll, lambda: now[0], sleep)
        self.assertEqual(calls, [(0, True), (12, False), (24, False), (32, True), (44, False)])
        self.assertEqual(publishes, [True]*5)

    def test_failure_backoff_no_busy_loop(self):
        now = [0]
        calls = []
        def poll(_state, extended):
            calls.append((now[0], extended))
            if len(calls) >= 4:
                raise StopIteration
            return False
        def sleep(seconds):
            self.assertGreater(seconds, 0)
            now[0] += seconds
        with self.assertRaises(StopIteration):
            s.run_loop(s.new_state(1, 1, False, NOW), lambda _: None, poll,
                       lambda: now[0], sleep, lambda _: None)
        self.assertEqual(calls, [(0, True), (2, True), (6, True), (14, True)])


class FileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.fd = os.open(self.dir, os.O_DIRECTORY | os.O_RDONLY)
        self.addCleanup(os.close, self.fd)

    def test_atomic_snapshot_and_mode(self):
        st = state()
        s.atomic_publish(self.fd, st)
        target = self.dir/s.SNAPSHOT
        self.assertEqual(json.loads(target.read_text()), st)
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        st["updated_at"] = "changed"
        s.atomic_publish(self.fd, st)
        self.assertEqual(json.loads(target.read_text()), st)
        self.assertEqual(list(self.dir.iterdir()), [target])

    def test_rename_failure_preserves_last_snapshot(self):
        s.atomic_publish(self.fd, state())
        target = self.dir/s.SNAPSHOT
        prior = target.read_bytes()
        with patch.object(s.os, "replace", side_effect=OSError):
            with self.assertRaises(OSError):
                s.atomic_publish(self.fd, state(True))
        self.assertEqual(target.read_bytes(), prior)
        self.assertEqual(list(self.dir.iterdir()), [target])

    def test_symlink_not_followed(self):
        victim = self.dir/"victim"
        victim.write_text("keep")
        (self.dir/s.SNAPSHOT).symlink_to(victim)
        with self.assertRaises(OSError):
            s.read_snapshot(self.fd)
        s.atomic_publish(self.fd, state())
        self.assertEqual(victim.read_text(), "keep")
        self.assertFalse((self.dir/s.SNAPSHOT).is_symlink())

    def test_size_limit(self):
        with patch.object(s, "MAX_SNAPSHOT", 10), self.assertRaises(cm.ConfigError):
            s.atomic_publish(self.fd, state())
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_lock_rejects_symlink(self):
        (self.dir/"observer.lock").symlink_to(self.dir/"missing")
        with self.assertRaises(OSError):
            s.acquire_lock(self.fd)


if __name__ == "__main__":
    unittest.main(verbosity=2)
