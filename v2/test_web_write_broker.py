import contextlib
import json
import os
import socket
import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock
import config_manager as cm
import operation_queue as q
import web_write_broker as w

SID = "a" * 32
NODE = "testnode"


class BrokerTest(unittest.TestCase):
    def setUp(self):
        self.create = dict(command="create-share", node=NODE, share_id=SID,
                           name="example", server="nas.example.test", policy="on-demand")
        self.record = w.create_record(self.create, NODE)
        self.publish = Mock(side_effect=lambda r, rev: r)
        self.store = Mock(node=NODE)
        self.store.catalog.return_value = [self.record]
        self.store.enqueue.side_effect = lambda req, digest: {"request": req, "state": {"status": "queued"}}
        self.open_store = lambda: contextlib.nullcontext(self.store)

    def call(self, message, **kwargs):
        return w.dispatch(message, check_node=lambda: NODE, catalog=lambda: [self.record],
                          publish=self.publish, open_store=self.open_store, **kwargs)

    def test_create_metadata_only(self):
        d = self.call(self.create)
        self.assertNotIn("credential_ref", d["share"])
        self.assertEqual(d["share"]["mount_point"], "/mnt/nas/example-"+SID)
        self.publish.assert_called_once_with(self.record, 0)
        self.store.enqueue.assert_not_called()

    def test_reject_creds_paths_and_other_node(self):
        for patch in ({"password":"not-allowed"}, {"mount_point":"/etc"}, {"node":"other"}, {"server":"http://x"}):
            with self.assertRaises(cm.ConfigError):
                self.call({**self.create, **patch})
        self.publish.assert_not_called()

    def test_policy_cas_and_no_runtime_operation(self):
        cmd=dict(command="set-policy",node=NODE,share_id=SID,expected_revision=1,policy="always")
        d=self.call(cmd)
        self.assertEqual(d["share"]["revision"],2)
        self.assertEqual(d["share"]["nodes"][NODE]["mount_policy"],"always")
        self.publish.assert_called_once()
        self.store.enqueue.assert_not_called()
        with self.assertRaises(cm.ConfigError):
            self.call({**cmd,"expected_revision":2})

    def test_prepare_and_explicit_enqueue(self):
        d=self.call(dict(command="prepare-action",node=NODE,share_id=SID,expected_revision=1,action="share-mount"))
        self.store.enqueue.assert_not_called()
        msg=dict(command="enqueue",node=NODE,request=d["request"],approval_digest=d["approval_digest"])
        self.assertEqual(self.call(msg)["operation"]["state"]["status"],"queued")
        self.store.enqueue.assert_called_once_with(d["request"],d["approval_digest"])
        with self.assertRaises(cm.ConfigError):
            self.call({**msg,"approval_digest":"0"*64})

    def test_reject_invalid_actions_and_stale_revision(self):
        for action in ("attachment-attach","exec"):
            with self.assertRaises(cm.ConfigError):
                self.call(dict(command="prepare-action",node=NODE,share_id=SID,expected_revision=1,action=action))
        with self.assertRaises(cm.ConfigError):
            self.call(dict(command="prepare-action",node=NODE,share_id=SID,expected_revision=2,action="share-mount"))
        self.store.enqueue.assert_not_called()
        req=q.prepare_action([self.record],NODE,"share-remove",SID)
        with self.assertRaises(cm.ConfigError):
            self.call(dict(command="enqueue",node=NODE,request=req,approval_digest="0"*64))
        self.store.enqueue.assert_not_called()
        self.assertEqual(self.call(dict(command="enqueue",node=NODE,request=req,approval_digest=q.digest(req)))["operation"]["state"]["status"],"queued")

    def test_prepare_startup_without_apply(self):
        snap={"fake":"test"}
        self.store.prepare_apply.return_value={"test":"prepared"}
        d=self.call(dict(command="prepare-startup-apply",node=NODE,share_id=SID,expected_revision=1,preview_id="b"*32),inspect_startup=lambda sid:snap)
        self.assertEqual(d["request"],{"test":"prepared"})
        self.store.prepare_apply.assert_called_once_with("b"*32,snap)
        self.store.enqueue.assert_not_called()

    def test_real_queue_storage_dedup_and_cas(self):
        with tempfile.TemporaryDirectory() as temp:
            records = [self.record]
            store = q.Store(Path(temp)/"share-manager"/"operations",NODE,lambda:NODE,lambda:records)
            self.open_store = lambda:contextlib.nullcontext(store)
            prepared = self.call(dict(command="prepare-action",node=NODE,share_id=SID,expected_revision=1,action="share-mount"))
            self.assertFalse(store.root.exists())
            msg=dict(command="enqueue",node=NODE,request=prepared["request"],approval_digest=prepared["approval_digest"])
            first=self.call(msg)["operation"]
            self.assertEqual(first["state"]["status"],"queued")
            self.assertTrue(self.call(msg)["operation"]["deduplicated"])
            self.assertEqual(len(store.list()["operations"]),1)
            self.assertEqual(self.call(dict(command="get-operation",node=NODE,operation_id=first["request"]["operation_id"]))["operation"],store.read(first["request"]["operation_id"]))

    def test_attachment_definition_policy_and_queue(self):
        aid = "b"*32
        records = []
        def save(record, revision):
            self.assertEqual(revision, records[0]["revision"] if records else 0)
            records[:] = [record]
            return record
        self.store.attachments.side_effect = lambda: records
        kwargs = dict(attachments=lambda: records, publish_attachment=save, owners=lambda: {"111":(NODE,"lxc")})
        create = dict(command="create-attachment",node=NODE,attachment_id=aid,share_id=SID,
                      guest_type="lxc",vmid="111",subdir="",guest_path="/mnt/media")
        a = self.call(create, **kwargs)["attachment"]
        self.assertFalse(a["desired_attached"])
        self.assertFalse(a["startup_enabled"])
        self.store.enqueue.assert_not_called()
        self.assertEqual(self.call(dict(command="attachment-catalog",node=NODE),**kwargs)["guests"],
                         [{"vmid":"111","type":"lxc"}])
        change = dict(command="set-attachment-policy",node=NODE,attachment_id=aid,
                      expected_revision=1,desired_attached=True,startup_enabled=False)
        self.assertEqual(self.call(change,**kwargs)["attachment"]["revision"],2)
        with self.assertRaises(cm.ConfigError):
            self.call(change,**kwargs)
        prep = dict(command="prepare-attachment-action",node=NODE,attachment_id=aid,
                    expected_revision=2,action="attachment-attach")
        result = self.call(prep,**kwargs)
        self.assertEqual(result["request"]["scope"]["attachment_id"],aid)
        self.store.enqueue.assert_not_called()
        message = dict(command="enqueue",node=NODE,request=result["request"],approval_digest=result["approval_digest"])
        with self.assertRaises(cm.ConfigError):
            self.call(message,**{**kwargs,"owners":lambda:{"111":("other","lxc")}})
        self.assertEqual(self.call(message,**kwargs)["operation"]["state"]["status"],"queued")

    def test_attachment_creation_rejects_remote_guest_and_invalid_paths(self):
        base=dict(command="create-attachment",node=NODE,attachment_id="b"*32,share_id=SID,
                  guest_type="lxc",vmid="111",subdir="",guest_path="/mnt/media")
        publish=Mock()
        for patch,owner in [({},("other","lxc")),({},(NODE,"vm")),
                            ({"subdir":"../escape"},(NODE,"lxc")),({"guest_path":"relative"},(NODE,"lxc")),
                            ({"password":"forbidden"},(NODE,"lxc"))]:
            with self.assertRaises(cm.ConfigError):
                self.call({**base,**patch},publish_attachment=publish,owners=lambda:{"111":owner})
        publish.assert_not_called()

    def test_socket_peer_and_duplicate_json(self):
        for raw,uid,expected in [(b'{"command":"catalog","command":"create-share"}',os.getuid(),False),
                                 (b'{"command":"catalog"}',os.getuid()+1,None),
                                 (b'{"command":"catalog"}',os.getuid(),True)]:
            left,right=socket.socketpair()
            with left,right:
                left.sendall(raw);left.shutdown(socket.SHUT_WR)
                run=Mock(return_value={"result":"test"})
                w.handle(right,uid,run)
                right.shutdown(socket.SHUT_WR)
                data=left.recv(4096)
                if expected is None:
                    self.assertEqual(data,b"")
                else:
                    self.assertEqual(json.loads(data)["ok"],expected)
                self.assertEqual(run.call_count,1 if expected else 0)


if __name__ == "__main__":
    unittest.main()
