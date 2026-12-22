import unittest
from contextlib import nullcontext
from unittest.mock import Mock, patch
import share_apply
import startup_guard
import watcher
import queue_worker as qw
import attachment_manager as am
import web_write_broker as broker

SID="a"*32
AID="b"*32
NODE="node1"

class AutoRegistrationTest(unittest.TestCase):
    def setUp(self):
        self.share=broker.create_record(dict(share_id=SID,name="test",server="nas.invalid",policy="on-demand"),NODE)
        self.attachment={"schema_version":1,"revision":1,"id":AID,"share_id":SID,"type":"lxc","vmid":"111",
                         "subdir":"","guest_path":"/mnt/test","desired_attached":False,"startup_enabled":False}
        self.obs={"ok":True,"read_only":True,"mode":"standalone","node":NODE,"warning_count":0,
            "inventory_complete_for_absence":True,"catalog_fingerprint":watcher.fingerprint([self.share]),
            "shares":[{"id":SID,"assignment":"assigned","registration":"absent","findings":["missing-registration"],
                       "credential_readiness":"provisioned","desired_revision":1,"identity_matches":None}],
            "attachment_catalog":{"fingerprint":am.fingerprint([self.attachment]),"definitions":[
               {"id":AID,"desired":self.attachment,"owner_node":NODE,"share_assignment":"assigned",
                "registration":"not-observed","findings":["attachment-registration-not-observed"]}]}}
    def request(self,history=()):
        return qw.registration_request(self.obs,NODE,self.obs["mode"],[self.share],[self.attachment],history)
    def test_share_then_attachment(self):
        req=self.request()
        self.assertEqual(req["operation_type"],"share-register")
        self.obs["shares"][0].update(registration="present",identity_matches=True,findings=[])
        req=self.request()
        self.assertEqual(req["operation_type"],"attachment-register")
        self.assertEqual(req["scope"]["attachment_id"],AID)
    def test_no_credential_or_partial_inventory(self):
        self.obs["shares"][0]["credential_readiness"]="missing"
        self.assertIsNone(self.request())
        self.obs["shares"][0]["credential_readiness"]="provisioned"
        self.obs["inventory_complete_for_absence"]=False
        self.assertIsNone(self.request())
    def test_never_repair_mount_or_attachment_drift(self):
        self.obs["shares"][0].update(registration="present",identity_matches=True,findings=["mount-drift"])
        self.obs["attachment_catalog"]["definitions"][0].update(registration="present",findings=["attachment-state-drift"])
        self.assertIsNone(self.request())
    def test_no_replay_until_explicit_removal_and_new_credentials(self):
        req=self.request()
        for status in ("queued","running","failed","blocked","uncertain","succeeded"):
            self.assertIsNone(self.request([{"request":req,"state":{"status":status}}]))
        removed={**req,"operation_type":"share-remove","requested_at":"9999-01-01T00:00:00+00:00"}
        self.assertEqual(self.request([{"request":req,"state":{"status":"succeeded"}},
            {"request":removed,"state":{"status":"succeeded"}}])["operation_type"],"share-register")
    def test_cluster_and_wrong_node(self):
        self.obs["mode"]="clustered"
        self.assertEqual(self.request()["operation_type"],"share-register")
        self.obs["node"]="other"
        self.assertIsNone(self.request())
    def test_registration_initial_always_enables_without_mount(self):
        self.share["nodes"][NODE]["mount_policy"]="always"
        row=self.obs["shares"][0]
        row["mount_policy"]="always"
        row["desired"]={k:self.share[k] for k in ("name","server","mount_point")}
        make=Mock()
        enable=Mock()
        mount=Mock(side_effect=AssertionError("registration must not mount"))
        def create(record,prepared,path):
            row.update(registration="present",identity_matches=True,findings=["mount-drift","startup-policy-drift"],
                observed={"mount_state":"absent","mounted":False,"service_enabled":False,
                          "service_active":"inactive","unit_file_state":"disabled","name":record["name"],
                          "dsm_ip":record["server"],"mount_point":record["mount_point"]})
        def set_startup(unit,desired):
            self.assertEqual(desired,"enabled")
            row["observed"].update(service_enabled=True,unit_file_state="enabled")
            row["findings"]=["mount-drift"]
            enable(unit,desired)
        with patch.object(share_apply.os,"geteuid",return_value=0):
            result=share_apply.execute("share-register",NODE,SID,Mock(),observe=lambda:self.obs,
                lock=lambda _:nullcontext(),check_cli=Mock(),get_record=lambda *_:self.share,get_cli=Mock(),
                readiness=lambda *_:"provisioned",mount=mount,path_check=Mock(),preflight=Mock(),
                create=create,unit_check=Mock(),set_startup=set_startup,check_node=lambda:NODE)
        self.assertEqual(result[0:2],("succeeded","share-registered"))
        enable.assert_called_once()
        mount.assert_not_called()
        state=startup_guard.share_state(self.obs,SID,NODE)
        self.assertEqual(state["mount_state"],"absent")
        self.assertEqual(state["current_startup"],"enabled")

    def test_metadata_preflight_skips_registered_and_remote(self):
        ready=Mock(return_value="provisioned")
        owners=Mock(return_value={"111":("other","lxc")})
        self.assertFalse(qw.possible_registration(NODE,[self.share],[self.attachment],[],
            readiness=ready,owners=owners,exists=lambda _:True))
        ready.assert_not_called()
        owners.assert_not_called()
        self.assertFalse(qw.possible_registration(NODE,[self.share],[self.attachment],[],
            readiness=lambda *_:"missing",owners=owners,exists=lambda _:False))
        self.assertTrue(qw.possible_registration(NODE,[self.share],[self.attachment],[],
            readiness=ready,owners=owners,exists=lambda _:False))

    def test_catalog_cas(self):
        self.obs["catalog_fingerprint"]="bad"
        self.assertIsNone(self.request())
