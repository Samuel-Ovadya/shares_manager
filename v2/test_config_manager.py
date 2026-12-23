"""Isolated configuration contract tests; no Proxmox host or credentials needed."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import config_manager as cm

SID = "a" * 32
OTHER = "b" * 32
NODE = "pve01"

def example(**updates):
    record = {
        "schema_version": 1, "revision": 1, "id": SID, "name": "work",
        "protocol": "smb", "server": "nas.example.test", "credential_ref": SID,
        "mount_point": "/mnt/nas/work", "distribution": "all-eligible-nodes",
        "default_mount_policy": "on-demand", "nodes": {NODE: {"mount_policy": "always"}},
    }
    record.update(updates)
    return record

def inventory(**updates):
    record = {
        "ok": True, "exit_code": 0, "schema_version": 1, "node": NODE, "errors": [],
        "shares": [{"id": SID, "name": "work", "dsm_ip": "203.0.113.6",
                    "mount_point": "/mnt/nas/work-" + SID, "mounted": True,
                    "service_enabled": True}],
    }
    record.update(updates)
    return record

class SchemaTests(unittest.TestCase):
    def test_global_definition_valid(self):
        self.assertEqual(cm.validate_share(example()), example())

    def test_explicit_selected_node(self):
        record = example(distribution="selected-nodes")
        self.assertEqual(cm.effective_policy(record, NODE, {NODE, "pve02"}), "always")
        self.assertIsNone(cm.effective_policy(record, "pve02", {NODE, "pve02"}))

    def test_global_defaults_and_eligibility(self):
        record = example()
        self.assertEqual(cm.effective_policy(record, "pve02", {"pve02"}), "on-demand")
        self.assertIsNone(cm.effective_policy(record, NODE, {"pve02"}))

    def test_manual_mount_policy(self):
        record = example(nodes={NODE: {"mount_policy": "manual"}})
        self.assertEqual(cm.effective_policy(record, NODE, {NODE}), "manual")

    def test_empty_global_assignments(self):
        self.assertEqual(cm.effective_policy(example(nodes={}), NODE, {NODE}), "on-demand")

    def test_selected_requires_nodes(self):
        with self.assertRaises(cm.ConfigError):
            cm.validate_share(example(distribution="selected-nodes", nodes={}))

    def test_bad_schema_version(self):
        for value in (True, 2, "1"):
            with self.subTest(value=value), self.assertRaises(cm.ConfigError):
                cm.validate_share(example(schema_version=value))

    def test_bad_revision(self):
        for value in (True, 0, -1, "1", 2**53):
            with self.subTest(value=value), self.assertRaises(cm.ConfigError):
                cm.validate_share(example(revision=value))

    def test_id_validation(self):
        for value in ("../share", "A"*32, "legacy", None, SID+"x"):
            with self.subTest(value=value), self.assertRaises(cm.ConfigError):
                cm.validate_share(example(id=value))

    def test_unknown_or_secret_fields_refused(self):
        for key in ("password", "username", "mounted", "service_enabled", "command"):
            with self.subTest(key=key), self.assertRaises(cm.ConfigError) as err:
                cm.validate_share(example(**{key:"DO-NOT-LOG"}))
            self.assertNotIn("DO-NOT-LOG", str(err.exception))

    def test_credential_reference_opaque(self):
        for value in ("root:password", "../creds", "password", None):
            with self.subTest(value=value), self.assertRaises(cm.ConfigError):
                cm.validate_share(example(credential_ref=value))

    def test_bad_protocol(self):
        with self.assertRaises(cm.ConfigError):
            cm.validate_share(example(protocol="nfs"))

    def test_invalid_server(self):
        for value in ("https://nas", "//nas", "nas/share", "nas host", "-nas", "nas..", "", "fe80::1%eth0"):
            with self.subTest(value=value), self.assertRaises(cm.ConfigError):
                cm.validate_share(example(server=value))

    def test_valid_server(self):
        for value in ("203.0.113.6", "nas", "NAS.Example.test.", "2001:db8::1"):
            with self.subTest(value=value):
                cm.validate_share(example(server=value))

    def test_mount_path_rejections(self):
        for value in ("/", "relative", "/mnt/../etc", "/mnt//nas", "/mnt/nas/",
                      "/mnt/nas/a,b", "/mnt/nas/a\\b", "/mnt/nas/a\n", "/mnt/nas/\ud800"):
            with self.subTest(value=value), self.assertRaises(cm.ConfigError):
                cm.validate_share(example(mount_point=value))

    def test_unknown_distribution(self):
        with self.assertRaises(cm.ConfigError):
            cm.validate_share(example(distribution="everyone"))

    def test_bad_node_or_policy(self):
        for nodes in ({"../node":{"mount_policy":"always"}}, {NODE:{"mount_policy":[]}},
                      {NODE:{"mount_policy":"always","password":"secret"}}, [], {NODE:{}}):
            with self.subTest(nodes=nodes), self.assertRaises(cm.ConfigError):
                cm.validate_share(example(nodes=nodes))

    def test_invalid_default_policy(self):
        with self.assertRaises(cm.ConfigError):
            cm.validate_share(example(default_mount_policy="mount-all"))

    def test_collection_unique_identity(self):
        with self.assertRaises(cm.ConfigError):
            cm.validate_collection([example(),example(name="other",mount_point="/mnt/nas/other")])

    def test_collection_duplicate_endpoint(self):
        with self.assertRaises(cm.ConfigError):
            cm.validate_collection([example(),example(id=OTHER,server="NAS.EXAMPLE.TEST.",
                                                     name="WORK",mount_point="/mnt/nas/other")])

    def test_collection_overlapping_paths(self):
        for path in ("/mnt/nas/work", "/mnt/nas/work/sub", "/mnt/nas"):
            with self.subTest(path=path), self.assertRaises(cm.ConfigError):
                cm.validate_collection([example(),example(id=OTHER,name="other",mount_point=path)])

    def test_collection_non_overlapping_prefix(self):
        self.assertEqual(len(cm.validate_collection(
            [example(),example(id=OTHER,name="other",mount_point="/mnt/nas/work2")])),2)

class ImportTests(unittest.TestCase):
    def test_import_preserves_identity_and_path(self):
        src=inventory()
        result=cm.preview_import(src)[0]
        self.assertEqual(result["id"], SID)
        self.assertEqual(result["mount_point"], src["shares"][0]["mount_point"])
        self.assertEqual(result["nodes"][NODE]["mount_policy"], "always")
        self.assertEqual(result["distribution"], "selected-nodes")
        self.assertEqual(result["credential_ref"], SID)

    def test_manual_mount_does_not_imply_always(self):
        src=inventory()
        src["shares"][0]["service_enabled"]=False
        record=cm.preview_import(src)[0]
        self.assertEqual(record["nodes"][NODE]["mount_policy"], "manual")
        self.assertNotIn("mounted", record)

    def test_unknown_startup_refused(self):
        src=inventory()
        src["shares"][0]["service_enabled"]=None
        with self.assertRaises(cm.ConfigError):
            cm.preview_import(src)

    def test_failed_partial_inventory_refused(self):
        for changes in ({"ok":False},{"exit_code":1},{"errors":["partial"]},{"schema_version":2}):
            with self.subTest(changes=changes), self.assertRaises(cm.ConfigError):
                cm.preview_import(inventory(**changes))

    def test_legacy_id_requires_adoption_decision(self):
        src=inventory()
        src["shares"][0]["id"]="legacy-share"
        with self.assertRaises(cm.ConfigError):
            cm.preview_import(src)

    def test_arbitrary_payload_not_copied(self):
        src=inventory()
        src["shares"][0]["password"]="DO-NOT-LOG"
        self.assertNotIn("DO-NOT-LOG",json.dumps(cm.preview_import(src)))

    def test_empty_inventory(self):
        self.assertEqual(cm.preview_import(inventory(shares=[])), [])

    def test_invalid_node(self):
        with self.assertRaises(cm.ConfigError):
            cm.preview_import(inventory(node="../remote"))

class FileTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)

    def write(self, name, value):
        path=self.root/name
        path.write_text(json.dumps(value),encoding="utf-8")
        return path

    def test_list_and_ignore_temporary_files(self):
        self.write(SID+".json",example())
        self.write(".temporary.json",{"partial":True})
        self.assertEqual(cm.list_definitions(self.root), [example()])

    def test_missing_directory_is_not_empty_inventory(self):
        with self.assertRaises(cm.ConfigError):
            cm.list_definitions(self.root/"missing")

    def test_filename_mismatch(self):
        self.write(OTHER+".json",example())
        with self.assertRaises(cm.ConfigError):
            cm.list_definitions(self.root)

    def test_invalid_published_filename(self):
        self.write("other.json",example())
        with self.assertRaises(cm.ConfigError):
            cm.list_definitions(self.root)

    def test_symlink_refused(self):
        original=self.write("source",example())
        (self.root/(SID+".json")).symlink_to(original)
        with self.assertRaises(cm.ConfigError):
            cm.list_definitions(self.root)

    def test_fifo_refused(self):
        fifo=self.root/(SID+".json")
        os.mkfifo(fifo)
        with self.assertRaises(cm.ConfigError):
            cm.read_json(fifo)

    def test_duplicate_json_key(self):
        with self.assertRaises(cm.ConfigError):
            cm.strict_json(b'{"id":"a","id":"b"}',100)

    def test_duplicate_nested_key(self):
        with self.assertRaises(cm.ConfigError):
            cm.strict_json(b'{"nodes":{"a":{},"a":{}}}',100)

    def test_invalid_json(self):
        for raw in (b'{"broken"', b'\xff', b'{"revision":NaN}'):
            with self.subTest(raw=raw), self.assertRaises(cm.ConfigError):
                cm.strict_json(raw,100)

    def test_oversized_json_refused(self):
        with self.assertRaises(cm.ConfigError):
            cm.strict_json(b" "*101,100)

    def test_cli_import_no_file_mutation(self):
        script=Path(cm.__file__).resolve()
        proc=subprocess.run([sys.executable,str(script),"preview-import"],
                            input=json.dumps(inventory()),text=True,capture_output=True,
                            cwd=self.root,check=True)
        result=json.loads(proc.stdout)
        self.assertTrue(result["ok"])
        self.assertTrue(result["preview"])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_cli_invalid_json_no_sensitive_output(self):
        script=Path(cm.__file__).resolve()
        proc=subprocess.run([sys.executable,str(script),"preview-import"],
                            input='DO-NOT-LOG',text=True,capture_output=True,cwd=self.root)
        self.assertEqual(proc.returncode,1)
        self.assertFalse(json.loads(proc.stdout)["ok"])
        self.assertNotIn("DO-NOT-LOG",proc.stdout+proc.stderr)

class WriterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.directory = self.root / "share-manager" / "shares"
        self.target = self.directory / (SID + ".json")
        self.record = example(distribution="selected-nodes")

    def publish(self, record=None, expected=0, recheck=lambda: NODE):
        return cm.publish_definition(self.directory, record or self.record,
                                     expected, NODE, recheck)

    def test_create_and_update(self):
        self.assertEqual(self.publish(), self.record)
        revised = dict(self.record, revision=2, nodes={NODE: {"mount_policy": "manual"}})
        self.assertEqual(self.publish(revised, 1), revised)
        self.assertEqual(cm.list_definitions(self.directory), [revised])

    def test_stale_and_missing_revision(self):
        self.publish()
        original = self.target.read_bytes()
        with self.assertRaisesRegex(cm.ConfigError, "Revision conflict"):
            self.publish()
        with self.assertRaisesRegex(cm.ConfigError, "Revision conflict"):
            self.publish(example(id=OTHER, revision=2), 1)
        self.assertEqual(self.target.read_bytes(), original)

    def test_revision_increment(self):
        with self.assertRaises(cm.ConfigError):
            self.publish(dict(self.record, revision=2))
        self.assertFalse(self.directory.exists())

    def test_immutable_identity(self):
        self.publish()
        for field, value in (("server", "other"), ("name", "media"),
                             ("mount_point", "/mnt/nas/other"), ("credential_ref", OTHER)):
            with self.subTest(field=field), self.assertRaisesRegex(cm.ConfigError, "Identity"):
                self.publish(dict(self.record, revision=2, **{field: value}), 1)

    def test_distribution_removal(self):
        self.publish(example())
        with self.assertRaisesRegex(cm.ConfigError, "assignment removal"):
            self.publish(dict(self.record, revision=2), 1)

    def test_foreign_node(self):
        with self.assertRaisesRegex(cm.ConfigError, "local node"):
            self.publish(dict(self.record, nodes={"pve02": {"mount_policy": "always"}}))
        self.assertFalse(self.directory.exists())

    def test_outside_mount_root(self):
        with self.assertRaisesRegex(cm.ConfigError, "Mount path outside"):
            self.publish(dict(self.record, mount_point="/etc/example"))
        self.assertFalse(self.directory.exists())

    def test_duplicate_endpoint(self):
        self.publish()
        with self.assertRaisesRegex(cm.ConfigError, "Duplicate SMB endpoint"):
            self.publish(dict(self.record, id=OTHER, mount_point="/mnt/nas/other"))

    def test_mode_changes_before_rename(self):
        self.publish()
        original = self.target.read_bytes()
        with patch.object(cm, "check_standalone", side_effect=[NODE, "other"]) as check:
            with self.assertRaisesRegex(cm.ConfigError, "Deployment changed"):
                self.publish(dict(self.record, revision=2), 1, check)
        self.assertEqual(self.target.read_bytes(), original)
        self.assertEqual(list(self.directory.iterdir()), [self.target])

    def test_failed_rename(self):
        self.publish()
        original = self.target.read_bytes()
        with patch.object(cm.os, "replace", side_effect=OSError("bad")):
            with self.assertRaisesRegex(cm.ConfigError, "failed or uncertain"):
                self.publish(dict(self.record, revision=2), 1)
        self.assertEqual(self.target.read_bytes(), original)
        self.assertEqual(list(self.directory.iterdir()), [self.target])

    def test_symlink_parent(self):
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        self.directory.parent.symlink_to(elsewhere, target_is_directory=True)
        with self.assertRaisesRegex(cm.ConfigError, "Unsafe configuration parent"):
            self.publish()
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_symlink_target(self):
        self.directory.mkdir(parents=True)
        elsewhere = self.root / "elsewhere"
        elsewhere.write_text("unmodified")
        self.target.symlink_to(elsewhere)
        with self.assertRaises(cm.ConfigError):
            self.publish()
        self.assertEqual(elsewhere.read_text(), "unmodified")

    def test_local_lock_serializes(self):
        lock = self.root / "lock" / "writer"
        with cm.local_writer_lock(lock):
            with self.assertRaisesRegex(cm.ConfigError, "busy"):
                with cm.local_writer_lock(lock):
                    self.fail("second writer acquired lock")
        with cm.local_writer_lock(lock):
            pass

    def test_unsafe_lock_file(self):
        lock = self.root / "lock" / "writer"
        lock.parent.mkdir()
        lock.symlink_to(self.root / "missing")
        with self.assertRaises(cm.ConfigError):
            with cm.local_writer_lock(lock):
                self.fail("unsafe lock acquired")

    def test_nonroot_publication_denied(self):
        with patch.object(cm.os, "geteuid", return_value=1000):
            with self.assertRaisesRegex(cm.ConfigError, "requires root"):
                cm.apply_standalone(self.record, 0)

class DeploymentTests(unittest.TestCase):
    members = {"nodename": NODE, "version": 0}
    mountinfo = "31 22 0:30 / /etc/pve rw,nosuid,nodev - fuse /dev/fuse rw,user_id=0"

    def test_standalone(self):
        self.assertEqual(cm.standalone_node(self.members, self.mountinfo, False), NODE)

    def test_cluster_config(self):
        with self.assertRaisesRegex(cm.ConfigError, "distributed lock"):
            cm.standalone_node(self.members, self.mountinfo, True)

    def test_ambiguous_members(self):
        for members in ({}, {"nodename": NODE, "version": False},
                        {"nodename": NODE, "version": 2},
                        dict(self.members, cluster={"quorate": 1})):
            with self.subTest(members=members), self.assertRaises(cm.ConfigError):
                cm.standalone_node(members, self.mountinfo, False)

    def test_unverified_mount(self):
        for mount in ("", self.mountinfo.replace("fuse /dev/fuse", "ext4 /dev/root"),
                      self.mountinfo.replace("rw", "ro"),
                      self.mountinfo + "\n" + self.mountinfo,
                      self.mountinfo.replace("/ /etc/pve", "/other /etc/pve")):
            with self.subTest(mount=mount), self.assertRaises(cm.ConfigError):
                cm.standalone_node(self.members, mount, False)

if __name__ == "__main__":
    unittest.main(verbosity=2)
