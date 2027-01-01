"""Targeted queue and attachment executor tests, no live PVE effects."""
from contextlib import contextmanager
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import attachment_apply as a
import attachment_manager as am
import config_manager as cm
import operation_queue as q
import queue_worker as worker
from test_attachment_manager import definition, IdentityFixture
from test_watcher import NODE,SID,AID,NOW,desired,attachment,inventory,compare


def observation(state):
    configured=state in ("attached","pending")
    rows=[] if state=="unregistered" else [attachment(configured=configured,
        recorded_attached=configured,attached=configured,
        mapping_matches=True if configured else None,pending=state=="pending",
        runtime="unknown", observed_guest_paths=None)]
    return compare(obs=inventory(attachments=rows))


class Executor(IdentityFixture):
    @contextmanager
    def lock(self,p):
        self.locks.append(p)
        try: yield
        finally: self.locks.pop()

    def run_action(self,action,states,**kw):
        attached=action in ("attachment-attach","attachment-stage","attachment-restart-attach")
        record=definition(desired_attached=attached)
        self.locks=[]
        self.call=Mock()
        self.delete=Mock()
        self.check=Mock()
        defs=Mock(return_value=[record])
        if action=="attachment-remove":
            self.delete.side_effect=lambda *_:setattr(defs,"return_value",[])
        args=dict(observe=Mock(side_effect=[observation(s) for s in states]),
                  lock=self.lock,check_cli=Mock(),get_cli=Mock(return_value=Path("/root/pveshare")),
                  definitions=defs,shares=lambda:[desired()],owners=lambda:{"102":(NODE,"vm")},
                  check_stopped=Mock(),check_no_device=Mock(),check_no_unit=Mock(),
                  call=self.call,delete=self.delete)
        check_request=kw.pop("check_request",self.check)
        args.update(kw)
        with patch.object(a.os,"geteuid",return_value=0),patch.object(cm,"check_standalone",return_value=NODE):
            return a.execute(action,NODE,AID,check_request,**args)

    def test_register_uses_cli_without_holding_cli_locks(self):
        def call(*_):
            self.assertEqual(self.locks,[cm.LOCK_FILE])
        self.assertEqual(self.run_action("attachment-register",["unregistered","detached"],call=call)[1],
                         "attachment-registered")

    def test_attach_keeps_registration_lock(self):
        def call(*_):
            self.assertEqual(tuple(self.locks),a.startup_apply.LOCKS[:2])
        self.assertEqual(self.run_action("attachment-attach",["detached","attached"],call=call)[1],
                         "attachment-attached")

    def test_detach_and_remove_separate(self):
        self.assertEqual(self.run_action("attachment-detach",["attached","detached"])[1],"attachment-detached")
        self.delete.assert_not_called()
        self.assertEqual(self.run_action("attachment-remove",["detached","unregistered"])[1],"attachment-removed")
        self.call.assert_not_called()

    def test_remove_desired_only(self):
        self.assertEqual(self.run_action("attachment-remove",["unregistered","unregistered"])[1],
                         "attachment-removed")

    def test_remove_attached_blocked(self):
        self.assertEqual(self.run_action("attachment-remove",["attached"])[0],"blocked")
        self.delete.assert_not_called()

    def test_stale_owner_and_running_guest_blocked(self):
        self.assertEqual(self.run_action("attachment-attach",[],owners=lambda:{"102":("other","vm")})[0],"blocked")
        self.call.assert_not_called()
        self.assertEqual(self.run_action("attachment-attach",["detached"],
            check_stopped=Mock(side_effect=cm.ConfigError("running")))[0],"blocked")
        self.call.assert_not_called()

    def test_stale_approval_blocks(self):
        def fail(*_):raise cm.ConfigError("stale")
        self.assertEqual(self.run_action("attachment-attach",["detached"],
            check_request=fail)[0],"blocked")
        self.call.assert_not_called()

    def test_failed_cli_or_postcheck_uncertain(self):
        self.assertEqual(self.run_action("attachment-attach",["detached"],
            call=Mock(side_effect=cm.ConfigError("partial")))[0],"uncertain")
        self.assertEqual(self.run_action("attachment-attach",["detached","detached"])[0],"uncertain")

    def test_noop_detached_checks_orphan(self):
        check=Mock(side_effect=cm.ConfigError("orphan"))
        self.assertEqual(self.run_action("attachment-detach",["detached"],check_no_device=check)[0],"blocked")
        self.call.assert_not_called()

    def test_staging_never_calls_power(self):
        power=Mock()
        result=self.run_action("attachment-stage",["detached","pending"],
            read_state=Mock(return_value="running"),run_power=power)
        self.assertEqual(result[1],"attachment-staged")
        power.assert_not_called()

    def test_restart_uses_graceful_shutdown_and_start(self):
        power=Mock()
        with patch.object(a.share_teardown,"read_config",return_value="name: test"):
            result=self.run_action("attachment-restart-attach",["detached","attached"],
                read_state=Mock(side_effect=["running","running","stopped","running"]),run_power=power)
        self.assertEqual(result[1],"attachment-attached-and-started")
        self.assertEqual([c.args[1] for c in power.call_args_list],["shutdown","start"])

    def test_restart_refuses_unknown_or_stopped_guest(self):
        for state in ("unknown","stopped","locked"):
            power=Mock()
            result=self.run_action("attachment-restart-attach",["detached"],
                read_state=Mock(return_value=state),run_power=power)
            self.assertEqual(result[0],"blocked")
            power.assert_not_called()
            self.call.assert_not_called()

    def test_cancel_pending_never_calls_power(self):
        power=Mock()
        result=self.run_action("attachment-cancel-pending",["pending","detached"],
            read_state=Mock(return_value="running"),run_power=power)
        self.assertEqual(result[1],"attachment-pending-cancelled")
        power.assert_not_called()


class Queue(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.items=[definition()]
        self.store=q.Store(Path(tmp.name)/"share-manager"/"operations",NODE,lambda:NODE,
                           lambda:[desired()],lambda:NOW,attachments=lambda:self.items)
    @contextmanager
    def open(self): yield self.store
    def req(self,action="attachment-attach"):
        return q.prepare_attachment([desired()],self.items,NODE,action,AID,now=NOW)
    def test_approval_binds_both_revisions_and_scope(self):
        req=self.req()
        self.assertEqual(set(req["expected"]),{"share_revision","share_digest","attachment_revision","attachment_digest"})
        with self.assertRaises(cm.ConfigError):self.store.enqueue(req)
        self.items=[definition(revision=2)]
        with self.assertRaises(cm.ConfigError):self.store.enqueue(req,q.digest(req))
    def test_worker_dispatch_and_result(self):
        req=self.req()
        self.store.enqueue(req,q.digest(req))
        def execute(action,node,aid,recheck):
            self.assertEqual((action,node,aid),("attachment-attach",NODE,AID));recheck()
            return "succeeded","attachment-attached",{"attachment_id":AID,"changed":True}
        out=worker.consume_once(self.open,"d"*32,"e"*32,apply_attachment=execute)
        self.assertEqual(out["operation"]["state"]["result_code"],"attachment-attached")
    def test_wrong_action_result_rejected(self):
        req=self.req("attachment-remove")
        self.store.enqueue(req,q.digest(req))
        claim=self.store.claim(req["operation_id"],1,"d"*32,"e"*32)["state"]["claim"]
        with self.assertRaises(cm.ConfigError):
            self.store.finish(req["operation_id"],claim,"succeeded","attachment-attached",{"attachment_id":AID,"changed":True})
    def test_attachment_scope_not_accepted_for_preview(self):
        req=self.req();req["operation_type"]="reconcile-preview"
        with self.assertRaises(cm.ConfigError):q.validate_request(req)
