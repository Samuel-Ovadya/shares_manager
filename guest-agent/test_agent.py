import unittest
from unittest.mock import Mock, patch
import json
import os
import stat
import tempfile
from pathlib import Path
from types import SimpleNamespace
import agent
A="a"*32; B="b"*32
C={"vmid":"102","mount_root":"/mnt","desktop_users":[],"endpoint":"https://agent.example.test"}
def item(a=A,**kw):
    return {"id":a,"name":"work","tag":"sm"+a[:12],"guest_path":"/mnt/work","device_state":"ready",
            "revision":1,"policy":"automatic","read_only":False,"shortcut":False,**kw}
class Reconcile(unittest.TestCase):
    def setUp(self):
        self.rows={};self.owned={};self.calls=[]
    def invoke(self,args):
        self.calls.append(args)
        if args[0].endswith("/mount"):
            self.rows[args[-1]]=[{"mid":"99","type":"virtiofs","tag":args[-2],"ro":False}]
        else:self.rows.pop(args[-1],None)
        return True
    def sync(self,items,boot="boot"):
        return agent.reconcile(C,items,self.owned,boot,table=lambda:self.rows,invoke=self.invoke,
            prepare=Mock(),create_shortcut=Mock(),persist=Mock())
    def test_mount_once_and_remove_owned(self):
        self.assertEqual(self.sync({A:item()})[0]["state"],"mounted")
        self.assertEqual(self.sync({A:item()})[0]["state"],"mounted")
        self.assertEqual(len(self.calls),1)
        self.sync({})
        self.assertEqual(len(self.calls),2)
        self.assertIn("/umount",self.calls[-1][0])
    def test_waiting_and_manual_preserve(self):
        self.sync({A:item()})
        self.sync({A:item(device_state="waiting")})
        self.sync({A:item(policy="manual")})
        self.assertEqual(len(self.calls),1)
    def test_manual_mount_never_adopted(self):
        self.rows["/mnt/work"]=[{"mid":"12","type":"virtiofs","tag":"sm"+A[:12],"ro":False}]
        self.sync({A:item()});self.sync({})
        self.assertEqual(self.calls,[])
    def test_replaced_mount_never_unmounted(self):
        self.sync({A:item()})
        self.rows["/mnt/work"][0]["mid"]="100"
        self.sync({})
        self.assertEqual(len(self.calls),1)
    def test_invalid_and_overlapping_paths(self):
        self.assertEqual(self.sync({A:item(guest_path="/etc")})[0]["state"],"conflict")
        self.assertEqual([s["state"] for s in self.sync({A:item(),B:item(B,guest_path="/mnt/work/sub")})],["conflict","conflict"])
        self.assertEqual(self.calls,[])
    def test_reboot_invalidates_ownership(self):
        self.sync({A:item()})
        self.sync({},boot="other")
        self.assertEqual(len(self.calls),1)
    def test_snapshot_fails_on_wrong_vmid(self):
        with self.assertRaises(agent.Unsafe):
            agent.validate_snapshot({"schema_version":1,"vmid":"103","complete":True,"attachments":[]},C)

class GuestPermissions(unittest.TestCase):
    def test_mkdir_works_under_service_umask_without_broadening_existing(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent=Path(tmp)/"new"
            previous=os.umask(0o077)
            try:
                agent.mkdir_traversable(parent)
                self.assertEqual(stat.S_IMODE(parent.stat().st_mode),0o711)
                private=Path(tmp)/"private"
                private.mkdir(mode=0o777)
                self.assertEqual(stat.S_IMODE(private.stat().st_mode),0o700)
                with self.assertRaises(FileExistsError):
                    agent.mkdir_traversable(private)
                self.assertEqual(stat.S_IMODE(private.stat().st_mode),0o700)
                after=Path(tmp)/"after"
                after.mkdir(mode=0o777)
                self.assertEqual(stat.S_IMODE(after.stat().st_mode),0o700)
            finally:
                os.umask(previous)

    def test_legacy_and_multi_user_config(self):
        base={k:v for k,v in C.items() if k!="desktop_users"}
        for values,want in [
            ({"desktop_user":"alice"},["alice"]),
            ({"desktop_user":""},[]),
            ({"desktop_users":["alice","bob"]},["alice","bob"]),
        ]:
            with patch.object(agent,"private_read",return_value=json.dumps({**base,**values}).encode()):
                self.assertEqual(agent.config()["desktop_users"],want)
        with patch.object(agent,"private_read",return_value=json.dumps({**base,"desktop_users":["alice","alice"]}).encode()):
            with self.assertRaises(agent.Unsafe):
                agent.config()

    def test_shortcuts_run_only_as_selected_nonroot_users(self):
        def user(name):
            if name=="missing":raise KeyError(name)
            return SimpleNamespace(pw_uid=0 if name=="root" else 1000,pw_name=name,pw_dir="/home/"+name)
        def desktop(args,**kwargs):
            name=args[2]
            return SimpleNamespace(stdout=("/home/"+name+"/Desktop\n").encode())
        c={**C,"desktop_users":["alice","missing","root","bob"]}
        with patch.object(agent.pwd,"getpwnam",side_effect=user), patch.object(agent.subprocess,"run",side_effect=desktop), patch.object(agent,"run") as link:
            agent.shortcut(c,item(shortcut=True),Path("/mnt/work"))
            calls=[call.args[0] for call in link.call_args_list]
            self.assertEqual([args[2] for args in calls],["alice","bob"])
            self.assertEqual([args[-1] for args in calls],["/home/alice/Desktop/work-aaaaaaaa","/home/bob/Desktop/work-aaaaaaaa"])
            self.assertTrue(all(args[-2]=="/mnt/work" for args in calls))

class AgentTransport(unittest.TestCase):
    def test_transient_retry_only(self):
        import urllib.error
        transient=urllib.error.HTTPError(C["endpoint"],429,"limited",{"Retry-After":"2"},None)
        fetch=Mock(side_effect=[transient,{"ok":True}])
        sleep=Mock()
        self.assertEqual(agent.fetch_configuration(C,"a"*64,fetch,sleep),{"ok":True})
        self.assertEqual(fetch.call_count,2)
        self.assertGreaterEqual(sleep.call_args.args[0],2)
        rejected=urllib.error.HTTPError(C["endpoint"],401,"unauthorized",{},None)
        fetch=Mock(side_effect=rejected)
        with self.assertRaises(urllib.error.HTTPError):
            agent.fetch_configuration(C,"a"*64,fetch,sleep)
        fetch.assert_called_once()

    def test_cached_mount_after_reboot_not_current(self):
        report={"schema_version":1,"attachments":[{"id":A,"state":"mounted"}]}
        with patch.object(agent,"private_read",return_value=json.dumps(report).encode()),patch.object(agent,"mount_table",return_value={}):
            status=agent.local_status()
        self.assertEqual(status["attachments"][0]["state"],"not-mounted")
        self.assertEqual(status["attachments"][0]["last_reported_state"],"mounted")
        self.assertFalse(status["last_report_current_boot"])
