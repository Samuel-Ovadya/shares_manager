"""Targeted registration/mount actions; no live PVE or SMB writes."""
from contextlib import contextmanager
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import config_manager as cm
import operation_queue as q
import queue_worker as worker
import share_apply as a
from test_watcher import desired, share, inventory, compare, NODE, SID, NOW


def obs(state):
    enabled=state=="enabled"
    if enabled: state="absent"
    rows = [] if state == "unregistered" else [
        share(mount_state=state, mounted=state == "matching", service_enabled=enabled,
              unit_file_state="enabled" if enabled else "disabled", service_active="inactive")]
    return compare(obs=inventory(shares=rows, attachments=[]))


class Executor(unittest.TestCase):
    def setUp(self):
        self.held = []
        self.check = Mock()
        self.mount = Mock(return_value="mounted")
        self.create = Mock()
        self.unit = Mock()
        self.record = desired()

    @contextmanager
    def lock(self, path):
        self.held.append(path)
        try:
            yield
        finally:
            self.held.pop()

    def run_action(self, action, states, readiness="provisioned", **overrides):
        args = dict(observe=Mock(side_effect=[obs(s) for s in states]),
                    lock=self.lock, check_cli=Mock(), get_record=Mock(return_value=self.record),
                    get_cli=Mock(return_value=Path("/root/pve_share_manager.sh")),
                    readiness=Mock(return_value=readiness), mount=self.mount,
                    path_check=Mock(return_value=Path("/mnt/nas/work")),
                    preflight=Mock(return_value=(None, None, None)), create=self.create,
                    unit_check=self.unit, dependencies=Mock())
        args.update(overrides)
        with patch.object(a.os, "geteuid", return_value=0), patch.object(cm, "check_standalone", return_value=NODE):
            return a.execute(action, NODE, SID, self.check, **args)

    def test_register_only_under_all_locks(self):
        self.create.side_effect = lambda *_: self.assertEqual(tuple(self.held), a.startup_apply.LOCKS)
        self.assertEqual(self.run_action("share-register", ["unregistered", "absent", "enabled"], set_startup=Mock()),
                         ("succeeded", "share-registered", {"share_id": SID, "changed": True}))
        self.mount.assert_not_called()
        self.assertEqual(self.unit.call_count,2)

    def test_register_idempotent(self):
        self.assertEqual(self.run_action("share-register", ["absent"])[1], "share-already-registered")
        self.create.assert_not_called()

    def test_registration_requires_credentials(self):
        self.assertEqual(self.run_action("share-register", ["unregistered"], "missing")[1],
                         "credential-not-provisioned")
        self.create.assert_not_called()

    def test_registration_crash_is_uncertain(self):
        self.create.side_effect = OSError("interrupted")
        self.assertEqual(self.run_action("share-register", ["unregistered"])[0], "uncertain")

    def test_mount_independently_of_attachments(self):
        def mount(*_):
            self.assertEqual(tuple(self.held), a.startup_apply.LOCKS[:2])
            return "mounted"
        self.mount.side_effect = mount
        self.assertEqual(self.run_action("share-mount", ["absent", "matching"])[1], "share-mounted")
        self.create.assert_not_called()

    def test_mount_denied_and_verified_absent(self):
        self.mount.return_value = "access-denied"
        self.assertEqual(self.run_action("share-mount", ["absent", "absent"]),
                         ("failed", "access-denied", None))

    def test_mount_unverified_postcondition_is_uncertain(self):
        self.assertEqual(self.run_action("share-mount", ["absent", "absent"])[0], "uncertain")

    def test_mount_already_matching_no_effect(self):
        self.assertEqual(self.run_action("share-mount", ["matching"], "unverified")[1],
                         "share-already-mounted")
        self.mount.assert_not_called()

    def test_mount_blocked_on_conflict_or_missing_registration(self):
        for state in ("conflict", "unregistered"):
            self.assertEqual(self.run_action("share-mount", [state])[0], "blocked")
        self.mount.assert_not_called()

    def test_stale_request_no_effect(self):
        self.check.side_effect = cm.ConfigError("configuration-changed")
        self.assertEqual(self.run_action("share-mount", ["absent"])[0], "blocked")
        self.mount.assert_not_called()

    def test_mount_path_blocks_existing_data_and_mount(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "nas"
            root.mkdir()
            path = root / "share"
            path.mkdir()
            fake_root = "1 0 0:1 / / rw - ext4 /dev/root rw\n"
            # /tmp itself is not an authorized parent, so mock lstat for
            # ancestors only to exercise leaf and mountinfo checks.
            original = Path.lstat
            def safe_stat(p):
                s = original(p)
                if p in path.parents or p == path:
                    from types import SimpleNamespace
                    return SimpleNamespace(st_uid=0, st_mode=0o40755)
                return s
            with patch.object(Path, "lstat", safe_stat):
                (path / "data").touch()
                with self.assertRaisesRegex(cm.ConfigError, "not-empty"):
                    a.empty_mount_path(str(path), root, fake_root)
                (path / "data").unlink()
                self.assertEqual(a.empty_mount_path(str(path), root, fake_root), path)
                with self.assertRaisesRegex(cm.ConfigError, "occupied"):
                    a.empty_mount_path(str(path), root, fake_root + f"2 1 0:2 / {path} rw - tmpfs tmpfs rw\n")

    def test_registration_writes_only_config_and_unit_not_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            conf, unit, mount = root/"share.conf", root/"share.service", root/"mount"
            secret = root/"credential"
            secret.write_bytes(b"fixture-only")
            with patch.object(a.subprocess, "run") as invoke:
                a.register(self.record, (conf, unit, b"unit fixture"), mount)
            self.assertEqual(secret.read_bytes(), b"fixture-only")
            self.assertIn(b"USERNAME=provisioned", conf.read_bytes())
            self.assertNotIn(b"fixture-only", conf.read_bytes())
            self.assertEqual(unit.read_bytes(), b"unit fixture")
            self.assertEqual(conf.stat().st_mode & 0o777, 0o600)
            self.assertEqual(invoke.call_args.args[0], ["/usr/bin/systemctl", "daemon-reload"])

    def test_mount_cli_only_accepts_bound_typed_failure(self):
        import json
        process = Mock(pid=123, returncode=1)
        reply = {"ok": False, "exit_code": 1, "resource": {"type": "share", "id": SID},
                 "result_code": "access-denied", "output": "untrusted diagnostic"}
        process.communicate.return_value = (json.dumps(reply).encode(), None)
        with patch.object(a, "mount_dependencies"), patch.object(a.subprocess, "Popen", return_value=process) as run, patch.object(a.os, "killpg"):
            self.assertEqual(a.mount_cli(Path("/root/pveshare"), SID), "access-denied")
            self.assertEqual(run.call_args.args[0], ["/root/pveshare", "--json", "mount", SID])
            reply["resource"]["id"] = "f"*32
            process.communicate.return_value = (json.dumps(reply).encode(), None)
            with self.assertRaises(cm.ConfigError):
                a.mount_cli(Path("/root/pveshare"), SID)



class QueueAction(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = q.Store(Path(tmp.name)/"share-manager"/"operations", NODE,
                             lambda: NODE, lambda: [desired()], lambda: NOW)

    @contextmanager
    def open(self):
        yield self.store

    def req(self, action):
        return q.prepare_action([desired()], NODE, action, SID, now=NOW)

    def test_action_requires_explicit_digest_and_share_scope(self):
        req = self.req("share-register")
        with self.assertRaisesRegex(cm.ConfigError, "approval"):
            self.store.enqueue(req)
        self.store.enqueue(req, q.digest(req))
        invalid = q.prepare([desired()], NODE, now=NOW)
        invalid["operation_type"] = "share-mount"
        with self.assertRaises(cm.ConfigError):
            q.validate_request(invalid)

    def test_worker_dispatches_mount_and_persists_denial(self):
        req = self.req("share-mount")
        self.store.enqueue(req, q.digest(req))
        def apply(action, node, sid, recheck):
            self.assertEqual((action, node, sid), ("share-mount", NODE, SID))
            recheck()
            return "failed", "access-denied", None
        result = worker.consume_once(self.open, "d"*32, "e"*32, apply_share=apply)
        self.assertEqual(result["operation"]["state"]["result_code"], "access-denied")

    def test_registration_cannot_report_mount_result(self):
        req = self.req("share-register")
        self.store.enqueue(req, q.digest(req))
        claim = self.store.claim(req["operation_id"], 1, "d"*32, "e"*32)["state"]["claim"]
        with self.assertRaises(cm.ConfigError):
            self.store.finish(req["operation_id"], claim, "failed", "access-denied")
        result = self.store.finish(req["operation_id"], claim, "succeeded", "share-registered",
                                   {"share_id": SID, "changed": True})
        self.assertEqual(result["state"]["status"], "succeeded")


if __name__ == "__main__":
    unittest.main()
