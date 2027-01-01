"""Guest lifecycle marker regression without touching the host's pmxcfs."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import guest_identity as gi
import config_manager as cm
import attachment_manager as am

class IdentityTests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.path=self.root/"nodes"/"a"/"qemu-server"/"102.conf"
        self.path.parent.mkdir(parents=True)
        self.tag=gi.marker("102")
        self.stat=os.fstat
    def read(self, node="a"):
        # Real file handling/modes, substitute ownership only for this fixture.
        def root_stat(fd):
            st=self.stat(fd)
            fields=list(st)
            fields[4]=0
            return os.stat_result(fields)
        with patch.object(gi.os,"fstat",side_effect=root_stat):
            return gi.current(node,"vm","102",self.root)
    def write(self,text):
        self.path.write_text(text)
        self.path.chmod(0o600)
    def test_stable_across_node_migration_but_not_generation_or_marker_change(self):
        self.write(f"tags: {self.tag}\nvmgenid: 12345678-1234-1234-1234-123456789abc\n")
        first=self.read()
        moved=self.root/"nodes"/"b"/"qemu-server"/"102.conf"
        moved.parent.mkdir(parents=True)
        self.path.rename(moved)
        self.assertEqual(first,self.read("b"))
        self.path=moved
        self.write(f"tags: {self.tag}\nvmgenid: 12345678-1234-1234-1234-123456789abd\n")
        self.assertNotEqual(first,self.read("b"))
        self.write(f"tags: {gi.marker('102')}\n")
        self.assertNotEqual(first,self.read("b"))
    def test_invalid_duplicate_snapshot_and_unsafe_marker_rejected(self):
        for text in ("name: test\n",f"[snapshot]\ntags: {self.tag}\n",
                     f"tags: {self.tag};{gi.marker('102')}\n",f"tags: {gi.marker('103')}\n",
                     f"tags: {self.tag}\nvmgenid: invalid\n"):
            with self.subTest(text=text):
                self.write(text)
                with self.assertRaises(cm.ConfigError):self.read()
        self.write(f"tags: {self.tag}\n")
        self.path.chmod(0o666)
        with self.assertRaises(cm.ConfigError):self.read()
        self.path.unlink()
        self.path.symlink_to(self.root/"not-a-config")
        with self.assertRaises(OSError):self.read()
    def test_owner_fails_closed_for_unbound_or_reused_guest(self):
        from test_attachment_manager import definition
        record=definition()
        owners={"102":("a","vm")}
        with patch.object(gi,"lookup",return_value="f"*64):
            self.assertIsNone(am.owner(record,owners))
        with patch.object(gi,"lookup",return_value=record["guest_instance"]):
            self.assertEqual(am.owner(record,owners),"a")
            record.pop("guest_instance")
            self.assertIsNone(am.owner(record,owners))
