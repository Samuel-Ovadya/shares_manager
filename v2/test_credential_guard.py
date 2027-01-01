"""Isolated local credential evidence and provisioning tests; no real secrets."""
import copy
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock
from contextlib import nullcontext
import credential_guard as g
import config_manager as cm
from test_watcher import SID, NODE, desired, compare, inventory
import watcher

DATA = b"username=test-user\npassword=fixture=only\n"


class CredentialTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.base = Path(t.name) / "root"
        self.base.mkdir(mode=0o700)
        self.cred = self.base / "credentials" / SID
        self.cred.parent.mkdir(mode=0o700)
        self.record = desired()

    def status(self, record=None):
        return g.readiness(record or self.record, NODE, self.base)

    def legacy(self, payload=DATA):
        self.cred.write_bytes(payload)
        self.cred.chmod(0o600)

    def test_missing(self):
        self.assertEqual(self.status(), "missing")

    def test_existing_requires_adoption(self):
        self.legacy()
        self.assertEqual(self.status(), "unverified")
        old = self.cred.stat()
        self.assertTrue(g.bind(self.record, NODE, "adopt", base=self.base))
        self.assertEqual(self.status(), "provisioned")
        self.assertEqual(old.st_ino, self.cred.stat().st_ino)
        self.assertEqual(old.st_mtime_ns, self.cred.stat().st_mtime_ns)
        self.assertEqual(self.cred.read_bytes(), DATA)
        self.assertFalse(g.bind(self.record, NODE, "adopt", base=self.base))

    def test_provision_no_overwrite(self):
        self.assertTrue(g.bind(self.record, NODE, "provision", DATA, self.base))
        self.assertEqual(self.status(), "provisioned")
        self.assertEqual(self.cred.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(cm.ConfigError):
            g.bind(self.record, NODE, "provision", b"username=b\npassword=test\n", self.base)
        self.assertEqual(self.cred.read_bytes(), DATA)

    def test_policy_change_does_not_invalidate(self):
        g.bind(self.record, NODE, "provision", DATA, self.base)
        updated = desired(revision=2, nodes={NODE: {"mount_policy": "manual"}})
        self.assertEqual(self.status(updated), "provisioned")

    def test_wrong_identity_invalidates(self):
        g.bind(self.record, NODE, "provision", DATA, self.base)
        for changes in ({"credential_ref": "b"*32}, {"server": "other.test"},
                        {"name": "different"}, {"mount_point": "/mnt/nas/other"}):
            self.assertEqual(self.status(desired(**changes)), "unverified")
        self.assertEqual(g.readiness(self.record, "other", self.base), "unverified")

    def test_replaced_credential_invalidates(self):
        g.bind(self.record, NODE, "provision", DATA, self.base)
        temp = self.cred.with_name("replacement")
        temp.write_bytes(DATA)
        temp.chmod(0o600)
        temp.replace(self.cred)
        self.assertEqual(self.status(), "unverified")

    def test_modified_credential_invalidates(self):
        g.bind(self.record, NODE, "provision", DATA, self.base)
        self.cred.write_bytes(DATA.replace(b"only", b"else"))
        self.assertEqual(self.status(), "unverified")
        with self.assertRaises(cm.ConfigError):
            g.bind(self.record, NODE, "adopt", base=self.base)

    def test_permissions_and_symlink(self):
        self.legacy()
        self.cred.chmod(0o644)
        self.assertEqual(self.status(), "invalid")
        self.cred.unlink()
        target = self.base / "other"
        target.write_bytes(DATA)
        target.chmod(0o600)
        self.cred.symlink_to(target)
        self.assertEqual(self.status(), "invalid")

    def test_hardlink_rejected(self):
        self.legacy()
        os.link(self.cred, self.cred.with_name("hardlink"))
        self.assertEqual(self.status(), "invalid")

    def test_bad_format(self):
        for data in (b"username=x\npassword=\n", DATA+b"domain=x\n", DATA.replace(b"only", b"x\x00")):
            with self.subTest(data=data), self.assertRaises(cm.ConfigError):
                g.validate_secret(data)

    def test_provision_refuses_existing_legacy_file(self):
        self.legacy()
        with self.assertRaises(cm.ConfigError):
            g.bind(self.record, NODE, "provision", DATA, self.base)
        self.assertEqual(self.cred.read_bytes(), DATA)

    def test_public_status_no_secrets_or_metadata(self):
        g.bind(self.record, NODE, "provision", DATA, self.base)
        _, manifest = g.paths(self.record, self.base)
        content = manifest.read_text()
        self.assertNotIn("fixture=only", content)
        self.assertNotIn("test-user", content)
        self.assertEqual(manifest.stat().st_mode & 0o777, 0o600)
        with patch.object(g, "protected_read", wraps=g.protected_read) as probe:
            self.assertEqual(self.status(), "provisioned")
            self.assertFalse(any(call.args[0] == self.cred and
                                 len(call.args) > 1 and call.args[1]
                                 for call in probe.call_args_list))

    def test_no_clobber_publisher(self):
        self.legacy()
        with self.assertRaises(FileExistsError):
            g.publish_new(self.cred, b"other")
        self.assertEqual(self.cred.read_bytes(), DATA)

    def test_unsafe_private_directory(self):
        self.cred.parent.chmod(0o755)
        self.assertEqual(self.status(), "invalid")

    def test_update_replaces_only_bound_secret_and_manifest(self):
        self.legacy()
        g.bind(self.record, NODE, "adopt", base=self.base)
        token = g.update_token(self.record, NODE, self.base)
        replacement = b"username=new-user\npassword=new-fixture\n"
        self.assertTrue(g.update(self.record, NODE, replacement, token, self.base))
        self.assertEqual(self.cred.read_bytes(), replacement)
        self.assertEqual(self.cred.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.status(), "provisioned")
        self.assertNotEqual(token, g.update_token(self.record, NODE, self.base))
        self.assertEqual(list(self.cred.parent.iterdir()), [self.cred])
        _, manifest = g.paths(self.record, self.base)
        self.assertNotIn("new-fixture", manifest.read_text())
        self.assertNotIn("new-user", manifest.read_text())

    def test_update_rejects_replay_and_stale_token(self):
        g.bind(self.record, NODE, "provision", DATA, self.base)
        token = g.update_token(self.record, NODE, self.base)
        g.update(self.record, NODE, DATA, token, self.base)
        with self.assertRaisesRegex(cm.ConfigError, "credential-state-changed"):
            g.update(self.record, NODE, DATA, token, self.base)
        self.cred.write_bytes(DATA)
        with self.assertRaisesRegex(cm.ConfigError, "credential-state-changed"):
            g.update(self.record, NODE, DATA, token, self.base)

    def test_update_can_repair_missing_or_stale_bound_file(self):
        g.bind(self.record, NODE, "provision", DATA, self.base)
        self.cred.unlink()
        self.assertEqual(self.status(), "missing")
        g.update(self.record, NODE, DATA, g.update_token(self.record, NODE, self.base), self.base)
        self.cred.write_bytes(DATA + b"invalid old data")
        self.assertEqual(self.status(), "unverified")
        g.update(self.record, NODE, DATA, g.update_token(self.record, NODE, self.base), self.base)
        self.assertEqual(self.status(), "provisioned")

    def test_update_cannot_overwrite_unbound_or_wrong_identity(self):
        self.legacy()
        self.assertIsNone(g.update_token(self.record, NODE, self.base))
        g.bind(self.record, NODE, "adopt", base=self.base)
        self.assertIsNone(g.update_token(desired(server="other.test"), NODE, self.base))
        with self.assertRaises(cm.ConfigError):
            g.update(desired(server="other.test"), NODE, DATA, "0"*64, self.base)
        self.assertEqual(self.cred.read_bytes(), DATA)

    def test_update_rejects_unsafe_file_and_invalid_input(self):
        g.bind(self.record, NODE, "provision", DATA, self.base)
        token = g.update_token(self.record, NODE, self.base)
        with self.assertRaises(cm.ConfigError):
            g.update(self.record, NODE, b"invalid", token, self.base)
        self.cred.chmod(0o644)
        self.assertIsNone(g.update_token(self.record, NODE, self.base))
        with self.assertRaises(cm.ConfigError):
            g.update(self.record, NODE, DATA, token, self.base)

    def test_manifest_failure_leaves_unverified_not_false_success(self):
        g.bind(self.record, NODE, "provision", DATA, self.base)
        token = g.update_token(self.record, NODE, self.base)
        real = g.publish_new
        def fail_manifest(path, payload, **kwargs):
            if path != self.cred:
                raise OSError("injected failure")
            return real(path, payload, **kwargs)
        with patch.object(g, "publish_new", side_effect=fail_manifest), self.assertRaises(OSError):
            g.update(self.record, NODE, DATA, token, self.base)
        self.assertEqual(self.status(), "unverified")
        g.update(self.record, NODE, DATA, g.update_token(self.record, NODE, self.base), self.base)
        self.assertEqual(self.status(), "provisioned")



class OperationTests(unittest.TestCase):
    def test_adopt_requires_matching_registration(self):
        with patch.object(g.os, "geteuid", return_value=0), \
             patch.object(cm, "check_standalone", return_value=NODE), \
             patch.object(g, "assigned_record", return_value=desired()), \
             patch.object(cm, "local_writer_lock", side_effect=lambda p: nullcontext()), \
             patch.object(watcher, "observe", return_value=compare(obs=inventory(shares=[]))), \
             patch.object(g, "bind") as bind:
            with self.assertRaisesRegex(cm.ConfigError, "local-registration"):
                g.perform(SID, "adopt")
            bind.assert_not_called()

    def test_provision_requires_verified_absence(self):
        with patch.object(g.os, "geteuid", return_value=0), \
             patch.object(cm, "check_standalone", return_value=NODE), \
             patch.object(g, "assigned_record", return_value=desired()), \
             patch.object(cm, "local_writer_lock", side_effect=lambda p: nullcontext()), \
             patch.object(watcher, "observe", return_value=compare()), \
             patch.object(g, "bind") as bind:
            with self.assertRaisesRegex(cm.ConfigError, "local-absence"):
                g.perform(SID, "provision", DATA)
            bind.assert_not_called()

    def test_provision_does_not_register_or_mount(self):
        absent = compare(obs=inventory(shares=[], attachments=[]))
        with patch.object(g.os, "geteuid", return_value=0), \
             patch.object(cm, "check_standalone", return_value=NODE), \
             patch.object(g, "assigned_record", return_value=desired()), \
             patch.object(cm, "local_writer_lock", side_effect=lambda p: nullcontext()), \
             patch.object(watcher, "observe", return_value=absent), \
             patch.object(g, "bind", return_value=True) as bind:
            result = g.perform(SID, "provision", DATA)
            bind.assert_called_once_with(desired(), NODE, "provision", DATA)
            self.assertFalse(result["authentication_verified"])

    def test_update_requires_matching_registration(self):
        with patch.object(g.os, "geteuid", return_value=0), \
             patch.object(cm, "check_standalone", return_value=NODE), \
             patch.object(g, "assigned_record", return_value=desired()), \
             patch.object(cm, "local_writer_lock", side_effect=lambda p: nullcontext()), \
             patch.object(watcher, "observe", return_value=compare(obs=inventory(shares=[]))), \
             patch.object(g, "update") as update:
            with self.assertRaisesRegex(cm.ConfigError, "local-registration"):
                g.perform(SID, "update", DATA, "0"*64)
            update.assert_not_called()

    def test_update_dispatch_no_service_or_mount(self):
        with patch.object(g.os, "geteuid", return_value=0), \
             patch.object(cm, "check_standalone", return_value=NODE), \
             patch.object(g, "assigned_record", return_value=desired()), \
             patch.object(cm, "local_writer_lock", side_effect=lambda p: nullcontext()), \
             patch.object(watcher, "observe", return_value=compare()), \
             patch.object(g, "update", return_value=True) as update:
            result = g.perform(SID, "update", DATA, "0"*64)
            update.assert_called_once_with(desired(), NODE, DATA, "0"*64)
            self.assertFalse(result["authentication_verified"])

    def test_stdin_update_does_not_echo_secret(self):
        stdin = Mock()
        stdin.buffer = io.BytesIO(DATA)
        stdout = io.StringIO()
        with patch.object(g.os, "geteuid", return_value=0), \
             patch.object(cm, "check_standalone", return_value=NODE), \
             patch.object(g, "assigned_record", return_value=desired()), \
             patch.object(g.sys, "argv", ["credential_guard.py", "update", SID, "--stdin",
                                              "--expected-token", "0"*64]), \
             patch.object(g.sys, "stdin", stdin), patch.object(g.sys, "stdout", stdout), \
             patch.object(g, "perform", return_value={"changed": True}) as perform:
            self.assertEqual(g.main(), 0)
            perform.assert_called_once_with(SID, "update", DATA, "0"*64, clustered=False)
            self.assertNotIn("fixture=only", stdout.getvalue())

    def test_watcher_propagates_only_readiness(self):
        with patch.object(watcher.os, "geteuid", return_value=0), \
             patch.object(watcher, "deployment", return_value=(NODE, "standalone", {NODE}, None)), \
             patch.object(cm, "list_definitions", return_value=[desired()]), \
             patch.object(watcher.attachment_manager, "list_definitions", return_value=[]), \
             patch.object(watcher.attachment_manager, "guest_owners", return_value={}), \
             patch.object(watcher, "registration_manifest", return_value={SID: (1,)}), \
             patch.object(watcher, "trusted_cli", return_value=Path("/fake/pveshare")), \
             patch.object(watcher, "run_inventory", return_value=inventory()), \
             patch.object(watcher, "utcnow", return_value=watcher.timestamp(inventory()["observed_at"])), \
             patch.object(g, "readiness", return_value="provisioned"):
            result = watcher.observe()
            self.assertEqual(result["shares"][0]["credential_readiness"], "provisioned")
            self.assertNotIn("authentication_verified", result["shares"][0])


if __name__ == "__main__":
    unittest.main()
