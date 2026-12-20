"""Isolated queue metadata tests; no real pmxcfs or infrastructure operations."""
import copy
import datetime as dt
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import config_manager as cm
import operation_queue as q
from test_watcher import desired, NOW, NODE, SID, OTHER


class ContractTests(unittest.TestCase):
    def req(self, **changes):
        r = q.prepare([desired()], NODE, operation_id=OTHER, now=NOW)
        r.update(changes)
        return r

    def test_node_request(self):
        r = self.req()
        self.assertEqual(q.validate_request(r), r)
        self.assertEqual(r["expected"], {"catalog_fingerprint": q.watcher.fingerprint([desired()])})

    def test_share_scope(self):
        r = q.prepare([desired()], NODE, share_id=SID, now=NOW)
        self.assertEqual(r["expected"]["share_revision"], 1)
        self.assertEqual(r["expected"]["share_digest"], q.digest(desired()))

    def test_scope_missing_share(self):
        with self.assertRaises(cm.ConfigError):
            q.prepare([desired()], NODE, share_id=OTHER, now=NOW)

    def test_unknown_fields_and_secret(self):
        with self.assertRaises(cm.ConfigError) as error:
            q.validate_request(self.req(password="SECRET"))
        self.assertNotIn("SECRET", str(error.exception))

    def test_invalid_id_node_scope_type(self):
        for changes in ({"operation_id": "../test"}, {"target_node": "../node"},
                        {"scope": {"kind":"node", "path":"/etc"}},
                        {"operation_type": "reconcile-apply"}, {"actor": "untrusted"},
                        {"schema_version": True}, {"expected": {"catalog_fingerprint": []}}):
            with self.subTest(changes=changes), self.assertRaises(cm.ConfigError):
                q.validate_request(self.req(**changes))

    def test_invalid_ttl(self):
        for ttl in (0, 301, True):
            with self.subTest(ttl=ttl), self.assertRaises(cm.ConfigError):
                q.prepare([desired()], NODE, ttl=ttl, now=NOW)

    def test_invalid_times(self):
        for raw in ("2026-12-20T12:00:00", "2026-12-20T12:00:00Z", "bad"):
            with self.subTest(raw=raw), self.assertRaises(cm.ConfigError):
                q.validate_request(self.req(requested_at=raw))

    def test_future_and_expired(self):
        r = self.req()
        for now in (NOW-dt.timedelta(seconds=1), NOW+dt.timedelta(seconds=300)):
            with self.assertRaises(cm.ConfigError):
                q.initial_state(r, now)

    def test_cancel_transition(self):
        r = self.req()
        s = q.initial_state(r, NOW)
        t = q.transition(r, s, 1, "cancelled", NOW)
        self.assertEqual((t["revision"], t["status"], t["result_code"]),
                         (2, "cancelled", "cancelled-by-operator"))

    def test_expiry_transition(self):
        r = self.req()
        s = q.initial_state(r, NOW)
        with self.assertRaises(cm.ConfigError):
            q.transition(r, s, 1, "expired", NOW)
        t = q.transition(r, s, 1, "expired", NOW+dt.timedelta(seconds=300))
        self.assertEqual(t["status"], "expired")

    def test_stale_revision_and_terminal(self):
        r = self.req()
        s = q.initial_state(r, NOW)
        with self.assertRaisesRegex(cm.ConfigError, "revision-conflict"):
            q.transition(r, s, 2, "cancelled", NOW)
        t = q.transition(r, s, 1, "cancelled", NOW)
        with self.assertRaisesRegex(cm.ConfigError, "invalid-transition"):
            q.transition(r, t, 2, "expired", NOW)

    def test_no_running_or_apply(self):
        r = self.req()
        with self.assertRaisesRegex(cm.ConfigError, "invalid-transition"):
            q.transition(r, q.initial_state(r, NOW), 1, "running", NOW)

    def test_request_digest_state_binding(self):
        r = self.req()
        s = q.initial_state(r, NOW)
        with self.assertRaisesRegex(cm.ConfigError, "state-request-mismatch"):
            q.validate_state(s, self.req(expires_at=(NOW+dt.timedelta(seconds=299)).isoformat()))


class StorageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)/"share-manager"/"operations"
        self.records = [desired()]
        self.now = NOW
        self.node = NODE
        self.store = q.Store(self.root, NODE, lambda: self.node,
                             lambda: self.records, lambda: self.now)
        self.req = q.prepare(self.records, NODE, operation_id=OTHER, now=NOW)

    def test_read_empty_no_writes(self):
        self.assertEqual(self.store.list(), {"operations": [], "errors": []})
        self.assertFalse(self.root.exists())

    def test_enqueue_and_readback(self):
        r = self.store.enqueue(self.req)
        self.assertEqual(r["state"]["status"], "queued")
        self.assertFalse(r["deduplicated"])
        self.assertEqual(self.store.read(OTHER)["request"], self.req)
        self.assertEqual(len(self.store.list()["operations"]), 1)

    def test_deduplicate_exact_payload_even_after_expiry(self):
        self.store.enqueue(self.req)
        self.now += dt.timedelta(seconds=301)
        self.assertTrue(self.store.enqueue(self.req)["deduplicated"])

    def test_conflicting_id(self):
        self.store.enqueue(self.req)
        with self.assertRaisesRegex(cm.ConfigError, "operation-id-conflict"):
            self.store.enqueue({**self.req, "expires_at": (NOW+dt.timedelta(seconds=299)).isoformat()})

    def test_wrong_node_no_creation(self):
        with self.assertRaisesRegex(cm.ConfigError, "wrong-target"):
            self.store.enqueue({**self.req, "target_node":"pve02"})
        self.assertFalse(self.root.exists())

    def test_stale_catalog_no_creation(self):
        self.records = [desired(revision=2)]
        with self.assertRaisesRegex(cm.ConfigError, "desired-configuration-changed"):
            self.store.enqueue(self.req)
        self.assertFalse(self.root.exists())

    def test_share_revision_and_digest(self):
        req = q.prepare(self.records, NODE, share_id=SID, now=NOW)
        self.records = [desired(nodes={NODE: {"mount_policy":"manual"}})]
        with self.assertRaisesRegex(cm.ConfigError, "desired-configuration-changed"):
            self.store.enqueue(req)

    def test_cancel_cas_and_immutable_request(self):
        self.store.enqueue(self.req)
        target = self.store.path(OTHER, "request")
        original = target.read_bytes()
        r = self.store.update(OTHER, 1, "cancelled")
        self.assertEqual(r["state"]["status"], "cancelled")
        self.assertEqual(original, target.read_bytes())
        with self.assertRaisesRegex(cm.ConfigError, "state-revision-conflict"):
            self.store.update(OTHER, 1, "cancelled")

    def test_expired_pending_and_expire(self):
        self.store.enqueue(self.req)
        self.now += dt.timedelta(seconds=300)
        self.assertTrue(self.store.read(OTHER)["expired_pending"])
        self.assertEqual(self.store.update(OTHER, 1, "expired")["state"]["status"], "expired")

    def test_partial_publication_not_recreated(self):
        real = self.store.publish
        def fail_second(path, *args, **kwargs):
            if path.name.endswith(".state.json"):
                raise cm.ConfigError("simulated failure")
            return real(path, *args, **kwargs)
        with patch.object(self.store, "publish", side_effect=fail_second), self.assertRaises(cm.ConfigError):
            self.store.enqueue(self.req)
        self.assertTrue(self.store.path(OTHER, "request").exists())
        self.assertFalse(self.store.path(OTHER, "state").exists())
        self.assertEqual(len(self.store.list()["errors"]), 1)
        with self.assertRaisesRegex(cm.ConfigError, "incomplete-operation"):
            self.store.enqueue(self.req)

    def test_corrupt_record_blocks_new_write(self):
        self.store.enqueue(self.req)
        self.store.path(OTHER, "state").write_text("{}")
        self.assertEqual(len(self.store.list()["errors"]), 1)
        with self.assertRaisesRegex(cm.ConfigError, "queue-incomplete"):
            self.store.enqueue(q.prepare(self.records, NODE, now=NOW))

    def test_directory_symlink_rejected(self):
        self.root.parent.mkdir()
        outside = self.root.parent/"outside"
        outside.mkdir()
        self.root.symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(cm.ConfigError, "unsafe-queue-directory"):
            self.store.enqueue(self.req)
        self.assertEqual(list(outside.iterdir()), [])

    def test_record_symlink_rejected(self):
        self.store.enqueue(self.req)
        target = self.store.path(OTHER, "state")
        outside = self.root.parent/"outside"
        target.rename(outside)
        target.symlink_to(outside)
        with self.assertRaises(cm.ConfigError):
            self.store.read(OTHER)

    def test_pending_limit(self):
        self.store.enqueue(self.req)
        with patch.object(q, "MAX_PENDING", 1), self.assertRaisesRegex(cm.ConfigError, "pending-limit"):
            self.store.enqueue(q.prepare(self.records, NODE, now=NOW))

    def test_total_limit_includes_terminal(self):
        self.store.enqueue(self.req)
        self.store.update(OTHER, 1, "cancelled")
        with patch.object(q, "MAX_RECORDS", 1), self.assertRaisesRegex(cm.ConfigError, "record-limit"):
            self.store.enqueue(q.prepare(self.records, NODE, now=NOW))

    def test_deployment_changed(self):
        self.node = "other"
        with self.assertRaisesRegex(cm.ConfigError, "deployment-changed"):
            self.store.enqueue(self.req)
        self.assertFalse(self.root.exists())

    def test_local_lock_rejects_concurrent_writer(self):
        path = self.root.parent/"locks"/"queue.lock"
        self.root.parent.mkdir()
        with cm.local_writer_lock(path):
            with self.assertRaises(cm.ConfigError):
                with cm.local_writer_lock(path):
                    self.fail("second writer acquired lock")

    def test_rename_failure_keeps_state(self):
        self.store.enqueue(self.req)
        with patch.object(q.os, "replace", side_effect=OSError), self.assertRaises(cm.ConfigError):
            self.store.update(OTHER, 1, "cancelled")
        self.assertEqual(self.store.read(OTHER)["state"]["status"], "queued")
        self.assertFalse(any(p.name.startswith(".operation-") for p in self.store.directory.iterdir()))

    def test_nonroot_and_cluster_cli_denied(self):
        with patch.object(q.os, "geteuid", return_value=1000):
            self.assertEqual(q.main(["list"]), 1)
        with patch.object(q.os, "geteuid", return_value=0), \
             patch.object(q.cm, "check_standalone", side_effect=cm.ConfigError("cluster denied")):
            self.assertEqual(q.main(["list"]), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
