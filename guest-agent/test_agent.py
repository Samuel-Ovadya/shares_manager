import unittest
from unittest.mock import Mock
import agent
A="a"*32; B="b"*32
C={"vmid":"102","mount_root":"/mnt","desktop_user":"","endpoint":"https://agent.example.test"}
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
