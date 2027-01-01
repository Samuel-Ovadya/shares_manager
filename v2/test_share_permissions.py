"""Mode catalog and secure path regression tests; no mounts or mutations."""
import json
import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock
import config_manager as cm
import attachment_manager as am
import web_write_broker as broker
from test_watcher import desired, NODE, SID


class Permissions(unittest.TestCase):
    def test_modes_validation_and_legacy_fallback(self):
        record=desired()
        with tempfile.TemporaryDirectory() as td:
            directory=Path(td)
            target=directory/(SID+".json")
            args=(SID,record["name"],record["server"],record["mount_point"],"0766","0750")
            target.write_text(json.dumps(record))
            self.assertEqual(cm.mount_modes(*args,directory=directory),("0766","0750"))
            target.write_text(json.dumps({**record,"file_mode":"0777","dir_mode":"0755"}))
            self.assertEqual(cm.mount_modes(*args,directory=directory),("0777","0755"))
            for mode in ("4777","0777,uid=1","0788","777",777):
                target.write_text(json.dumps({**record,"file_mode":mode,"dir_mode":"0755"}))
                with self.assertRaises(cm.ConfigError):
                    cm.mount_modes(*args,directory=directory)

    def test_revisioned_update_only(self):
        record=desired()
        publish=Mock(side_effect=lambda r,rev:r)
        msg={"command":"set-share-modes","node":NODE,"share_id":SID,
             "expected_revision":record["revision"],"file_mode":"0777","dir_mode":"0755"}
        result=broker.dispatch(msg,check_node=lambda:NODE,catalog=lambda:[record],publish=publish)
        self.assertEqual(result["share"]["file_mode"],"0777")
        self.assertEqual(result["share"]["revision"],record["revision"]+1)
        publish.assert_called_once()

    def test_guest_path_restriction(self):
        for path in ("/etc","/root","/usr/bin","/mnt","/mnt/../etc","/mnt//data","/mnt/./data","/mnt/data,ro=1","/mnt-data"):
            for kind in ("vm","lxc"):
                self.assertFalse(am.secure_guest_path(path,kind),path)
        self.assertTrue(am.secure_guest_path("/mnt/nas/work","vm"))
        self.assertTrue(am.secure_guest_path("/mnt/nas/work","lxc"))
        self.assertTrue(am.secure_guest_path("","vm"))
        self.assertFalse(am.secure_guest_path("","lxc"))
