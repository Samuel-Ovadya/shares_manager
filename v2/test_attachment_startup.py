"""Focused startup-only tests; no real systemd or Proxmox changes."""
from contextlib import contextmanager
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import attachment_apply as a
import attachment_startup as p
import config_manager as cm
import operation_queue as q
import queue_worker as worker
from test_attachment_manager import definition, IdentityFixture
from test_watcher import AID,NODE,SID,NOW,attachment,desired,inventory,compare,share


def obs(state="absent", **changes):
    row=attachment(service_enabled=state=="enabled",unit_file_state="not-found" if state=="absent" else state,**changes)
    d=compare(obs=inventory(attachments=[row]))
    d["shares"][0]["credential_readiness"]="provisioned"
    return d


class Policy(unittest.TestCase):
    def setUp(self):
        self.record=definition(startup_enabled=True)
        self.path=p.units.UNIT_DIR/p.unit_name(AID)

    def props(self,state):
        return dict(Names=p.unit_name(AID),LoadState="not-found" if state=="absent" else "loaded",
                    ActiveState="inactive",SubState="dead",FragmentPath="" if state=="absent" else str(self.path),
                    DropInPaths="",UnitFileState="" if state=="absent" else state,NeedDaemonReload="no")

    def inspect(self,state,**kw):
        args=dict(read=lambda _:p.expected_unit(self.record),show=lambda _:self.props(state),exists=lambda _:state!="absent")
        args.update(kw)
        return p.inspect_unit(self.record,obs(state)["attachments"][0]["observed"],**args)

    def test_recognizes_absent_and_exact_unit(self):
        for state in ("absent","enabled","disabled"):
            self.assertEqual(self.inspect(state),state)

    def test_legacy_or_overridden_unit_rejected(self):
        with self.assertRaises(cm.ConfigError): self.inspect("enabled",read=lambda _:b"ExecStop=detach")
        with self.assertRaises(cm.ConfigError): self.inspect("enabled",show=lambda _:{**self.props("enabled"),"DropInPaths":"override"})
        with self.assertRaises(cm.ConfigError): self.inspect("enabled",show=lambda _:{**self.props("enabled"),"ActiveState":"active"})

    def test_boot_unit_has_no_mutation_or_stop(self):
        unit=p.expected_unit(self.record).decode()
        self.assertIn("Before=pve-guests.service",unit)
        self.assertIn("Requires=share-manager@"+SID,unit)
        self.assertNotIn("ExecStop",unit)
        self.assertNotIn(" --now",unit)
        self.assertIn(" verify "+AID,unit)

    def test_dependency_ready_and_manual_blocked(self):
        d=obs()
        guard=Mock()
        p.dependency(self.record,desired(),NODE,d,d["attachments"][0]["observed"],Path("/root/pveshare"),guard)
        guard.assert_called_once()
        d["shares"][0]["mount_policy"]="manual"
        with self.assertRaises(cm.ConfigError):
            p.dependency(self.record,desired(),NODE,d,d["attachments"][0]["observed"],Path("/root/pveshare"),guard)
        d=obs();d["shares"][0]["credential_readiness"]="missing"
        with self.assertRaises(cm.ConfigError):
            p.dependency(self.record,desired(),NODE,d,d["attachments"][0]["observed"],Path("/root/pveshare"),guard)

    def test_imported_always_share_does_not_require_credential_replacement(self):
        d=obs()
        d["shares"][0]["credential_readiness"]="unverified"
        p.dependency(self.record,desired(),NODE,d,d["attachments"][0]["observed"],Path("/root/pveshare"),Mock())
        d["shares"][0]["mount_policy"]="on-demand"
        with self.assertRaises(cm.ConfigError):
            p.dependency(self.record,desired(),NODE,d,d["attachments"][0]["observed"],Path("/root/pveshare"),Mock())

    def test_change_never_starts_or_stops(self):
        with tempfile.TemporaryDirectory() as t,patch.object(p.units,"UNIT_DIR",Path(t)),patch.object(p,"systemctl") as command,patch.object(p.units,"read_unit",side_effect=lambda path:path.read_bytes()):
            name=p.unit_name(AID)
            p.change(self.record,"absent",True)
            self.assertEqual((Path(t)/name).read_bytes(),p.expected_unit(self.record))
            self.assertEqual([c.args for c in command.call_args_list],[("daemon-reload",),("enable",name)])
            command.reset_mock()
            p.change(self.record,"enabled",False)
            self.assertFalse((Path(t)/name).exists())
            self.assertEqual([c.args for c in command.call_args_list],[("disable",name),("daemon-reload",)])


class Execution(IdentityFixture):
    @contextmanager
    def lock(self,path):
        self.held.append(path)
        try: yield
        finally:self.held.pop()

    def run_policy(self,enable,states,**kw):
        self.held=[]
        self.change=Mock(side_effect=lambda *_:self.assertEqual(tuple(self.held),a.startup_apply.LOCKS))
        self.call=Mock()
        self.dependency=Mock()
        self.inspect=Mock(side_effect=states)
        record=definition(startup_enabled=enable)
        args=dict(observe=Mock(side_effect=[obs(s) for s in states]),lock=self.lock,check_cli=Mock(),
                  get_cli=lambda:Path("/root/pveshare"),definitions=lambda:[record],shares=lambda:[desired()],
                  owners=lambda:{"102":(NODE,"vm")},call=self.call,change_policy=self.change,
                  check_dependency=self.dependency,inspect_policy=self.inspect,check_stopped=Mock(side_effect=AssertionError("do not stop guest")))
        check=kw.pop("check_request",Mock())
        args.update(kw)
        with patch.object(a.os,"geteuid",return_value=0),patch.object(cm,"check_standalone",return_value=NODE):
            return a.execute("attachment-enable-startup" if enable else "attachment-disable-startup",NODE,AID,check,**args)

    def test_enable_disable_and_idempotency(self):
        for enable,states,code in ((True,["absent","enabled"],"attachment-startup-enabled"),
                                   (True,["enabled"],"attachment-startup-already-enabled"),
                                   (False,["enabled","absent"],"attachment-startup-disabled"),
                                   (False,["absent"],"attachment-startup-already-disabled")):
            with self.subTest(code=code):
                self.assertEqual(self.run_policy(enable,states)[1],code)
                self.call.assert_not_called()
                self.assertEqual(self.change.call_count,int(len(states)>1))

    def test_stale_approval_or_dependency_blocks(self):
        for kw in (dict(check_request=Mock(side_effect=cm.ConfigError("stale"))),
                   dict(check_dependency=Mock(side_effect=cm.ConfigError("manual")))):
            self.assertEqual(self.run_policy(True,["absent"],**kw)[0],"blocked")
            self.change.assert_not_called()

    def test_failed_postcondition_uncertain(self):
        self.assertEqual(self.run_policy(True,["absent","disabled"])[0],"uncertain")

    def test_drift_after_change_uncertain(self):
        self.assertEqual(self.run_policy(True,["absent","enabled"],
            observe=Mock(side_effect=[obs(),obs("enabled",configured=False,recorded_attached=False,mapping_matches=None,attached=False)]))[0],"uncertain")


class Queue(unittest.TestCase):
    def test_dispatch_both_actions(self):
        for enable,action,code in ((True,"attachment-enable-startup","attachment-startup-enabled"),
                                   (False,"attachment-disable-startup","attachment-startup-disabled")):
            with tempfile.TemporaryDirectory() as t:
                items=[definition(startup_enabled=enable)]
                store=q.Store(Path(t)/"share-manager"/"operations",NODE,lambda:NODE,lambda:[desired()],lambda:NOW,attachments=lambda:items)
                req=q.prepare_attachment([desired()],items,NODE,action,AID,now=NOW)
                store.enqueue(req,q.digest(req))
                @contextmanager
                def open_store():yield store
                def execute(act,node,aid,check):
                    self.assertEqual((act,node,aid),(action,NODE,AID));check()
                    return "succeeded",code,{"attachment_id":AID,"changed":True}
                result=worker.consume_once(open_store,"d"*32,"e"*32,apply_attachment=execute)
                self.assertEqual(result["operation"]["state"]["result_code"],code)
