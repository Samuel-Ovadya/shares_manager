"""Targeted teardown tests; no systemd, NAS or live guest effects."""
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import config_manager as cm
import share_teardown as t
import share_apply as a
import operation_queue as q
import test_share_apply as fixture
from test_watcher import desired, NODE, SID


class TeardownTests(unittest.TestCase):
    setUp = fixture.Executor.setUp
    lock = fixture.Executor.lock
    run_action = fixture.Executor.run_action

    def run_teardown(self, action, states, **changes):
        args = dict(dependency_check=Mock(), mount_safety=Mock(), unmount=Mock(return_value=True),
                    remove_preflight=Mock(return_value=()), remove=Mock(), removed_check=Mock())
        args.update(changes)
        return self.run_action(action, states, **args)

    def test_unmount_keeps_all_locks_and_does_not_require_credentials(self):
        def unmount(_):
            self.assertEqual(tuple(self.held), a.startup_apply.LOCKS)
            return True
        outcome = self.run_teardown("share-unmount", ["matching", "absent"],
                                    unmount=unmount, readiness="missing")
        self.assertEqual(outcome, ("succeeded", "share-unmounted", {"share_id": SID, "changed": True}))

    def test_dependency_blocks_both_actions(self):
        for action in ("share-unmount", "share-remove"):
            effect = Mock()
            outcome = self.run_teardown(action, ["matching"], unmount=effect, remove=effect,
                dependency_check=Mock(side_effect=cm.ConfigError("reference")))
            self.assertEqual(outcome[1], "share-dependency-not-cleared")
            effect.assert_not_called()

    def test_busy_unmount_never_retry(self):
        effect = Mock(return_value=False)
        self.assertEqual(self.run_teardown("share-unmount", ["matching", "matching"], unmount=effect),
                         ("failed", "unmount-failed", None))
        effect.assert_called_once()

    def test_unmount_missing_postcondition_uncertain(self):
        self.assertEqual(self.run_teardown("share-unmount", ["matching", "matching"])[0], "uncertain")

    def test_remove_requires_unmounted(self):
        effect = Mock()
        self.assertEqual(self.run_teardown("share-remove", ["matching"], remove=effect)[0], "blocked")
        effect.assert_not_called()

    def test_remove_and_verify_absence(self):
        effect = Mock()
        self.assertEqual(self.run_teardown("share-remove", ["absent", "unregistered"], remove=effect)[1],
                         "share-removed")
        effect.assert_called_once()

    def test_remove_uncertain_on_partial_failure(self):
        self.assertEqual(self.run_teardown("share-remove", ["absent"],
                         remove=Mock(side_effect=OSError("partial")))[0], "uncertain")

    def test_managed_attachment_reference_blocks(self):
        observation = fixture.obs("matching")
        observation["attachments"] = [{"observed": {"share_id": SID}}]
        with self.assertRaisesRegex(cm.ConfigError, "managed-attachment"):
            t.dependencies_clear(desired(), NODE, observation)

    def test_path_reference_boundaries(self):
        target = Path("/mnt/nas/work")
        for text in ("mp0: /mnt/nas/work/sub,mp=/data", "path /mnt/nas", "path /mnt/nas/work"):
            self.assertTrue(t.path_reference(text, target))
        self.assertFalse(t.path_reference("mp0: /mnt/nas/work-other,mp=/data", target))

    def test_mount_identity_nested_and_duplicate_device(self):
        record = desired()
        row = (Path(record["mount_point"]), "0:22", "/", "cifs", "//nas.test/work")
        t.mount_safe(record, True, [row])
        for extra in ((Path("/mnt/nas/work/child"), "0:23", "/", "tmpfs", "tmpfs"),
                      (Path("/other"), "0:22", "/", "cifs", "//nas.test/work")):
            with self.assertRaises(cm.ConfigError):
                t.mount_safe(record, True, [row, extra])

    def test_normal_umount_only(self):
        with patch.object(t.subprocess, "run", return_value=Mock(returncode=1)) as run:
            self.assertFalse(t.unmount(desired()))
        self.assertEqual(run.call_args.args[0], ["/usr/bin/umount", "--", "/mnt/nas/work"])


class QueueTeardown(unittest.TestCase):
    setUp = fixture.QueueAction.setUp
    open = fixture.QueueAction.open
    req = fixture.QueueAction.req

    def test_remove_result_is_operation_specific(self):
        req = self.req("share-remove")
        self.store.enqueue(req, q.digest(req))
        claim = self.store.claim(req["operation_id"], 1, "d"*32, "e"*32)["state"]["claim"]
        with self.assertRaises(cm.ConfigError):
            self.store.finish(req["operation_id"], claim, "succeeded", "share-unmounted",
                              {"share_id": SID, "changed": True})
        self.store.finish(req["operation_id"], claim, "succeeded", "share-removed",
                          {"share_id": SID, "changed": True})
