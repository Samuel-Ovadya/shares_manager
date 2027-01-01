"""Focused migration tests with fake services and temporary backup paths."""
import importlib.util
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import json
import tempfile
import unittest

ROOT=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location("migration",ROOT/"migrate-to-cluster.py")
m=importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.raw=json.dumps({"transport":"http","enable_writes":True,"nodes":[],
                             "write_origins":["https://shares.example","https://shares.example:444"],
                             "registration":{"enabled":True,"allowed_cidrs":["192.168.1.1/32"]}}).encode()
        self.record={"phase":"prepared","ctid":"110","node":"node-a","snapshot":{"catalog":"x"}}
        self.scope=m.cc.Scope("node-a","clustered",frozenset({"node-a"}))

    def test_only_enable_flags(self):
        new=json.loads(m.cluster_config(self.raw))
        self.assertTrue(new.pop("enable_cluster_catalog"))
        self.assertTrue(new.pop("enable_cluster_effects"))
        self.assertEqual(new,json.loads(self.raw))
        self.assertEqual(m.origins(self.raw),["https://shares.example","https://shares.example:444"])
        for old in ({"enable_writes":False},{"transport":"https"},{"enable_cluster_catalog":True}):
            with self.assertRaises(m.cm.ConfigError):
                m.cluster_config(json.dumps({**json.loads(self.raw),**old}).encode())

    def test_only_same_single_quorate_node(self):
        for scope in (m.cc.Scope("other","clustered",frozenset({"other"})),
                      m.cc.Scope("node-a","clustered",frozenset({"node-a","peer"})),
                      m.cc.Scope("node-a","standalone",frozenset({"node-a"}))):
            with patch.object(m.cc,"scope",return_value=scope),self.assertRaises(m.cm.ConfigError):
                m.single_scope("clustered","node-a")
        with patch.object(m.cc,"scope",return_value=self.scope):
            self.assertEqual(m.single_scope("clustered","node-a"),self.scope)

    def test_pending_or_uncertain_queue_refused(self):
        for status in ("queued","running","uncertain","unknown"):
            with self.assertRaises(m.cm.ConfigError):
                m.clean_queue({"errors":[],"operations":[{"state":{"status":status}}]})
        with self.assertRaises(m.cm.ConfigError):
            m.clean_queue({"errors":["malformed"],"operations":[]})
        m.clean_queue({"errors":[],"operations":[{"state":{"status":s}} for s in
                      ("succeeded","blocked","failed","expired","cancelled","reviewed")]})

    def test_fingerprint_changes_and_symlinks_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)
            (p/"entry").write_text("original")
            old=m.tree_hash(p)
            (p/"entry").write_text("changed")
            self.assertNotEqual(m.tree_hash(p),old)
            (p/"link").symlink_to(p/"entry")
            with self.assertRaises(m.cm.ConfigError):
                m.tree_hash(p)

    def test_wrong_ct_or_phase_refused_before_actions(self):
        for record in ({**self.record,"phase":"completed"},{**self.record,"ctid":"999"}):
            with patch.object(m,"verify_payload") as payload,self.assertRaises(m.cm.ConfigError):
                m.verify_saved("110",record,"clustered")
            payload.assert_not_called()

    def test_changed_snapshot_blocks_apply(self):
        with tempfile.TemporaryDirectory() as tmp:
            state=Path(tmp)
            reg=b"registry"
            worker=b"worker"
            for name,content in (("nodes.json",self.raw),("registered-nodes.json",reg),("worker.service",worker)):
                (state/name).write_bytes(content)
            record={**self.record,"web":m.digest(self.raw),"registry":m.digest(reg),"worker":m.digest(worker)}
            with patch.object(m,"STATE",state),patch.object(m,"private_read",side_effect=lambda p:p.read_bytes()), \
                 patch.object(m,"single_scope",return_value=self.scope),patch.object(m,"verify_payload"), \
                 patch.object(m,"paused"),patch.object(m,"validate_ct",return_value=self.raw), \
                 patch.object(m,"registry",return_value=reg),patch.object(m,"unit_preflight",return_value=worker), \
                 patch.object(m.cm,"local_writer_lock",side_effect=lambda p:nullcontext()), \
                 patch.object(m,"snapshot",return_value={"catalog":"different"}):
                with self.assertRaisesRegex(m.cm.ConfigError,"catalog-or-local-data-changed"):
                    m.verify_saved("110",record,"clustered")

    def test_prepare_stops_before_backup_and_records_identity(self):
        events=[]
        standalone=m.cc.Scope("node-a","standalone",frozenset({"node-a"}))
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            state=root/"state"
            unit=root/"units";unit.mkdir()
            local=root/"local";local.mkdir()
            catalog=root/"catalog";catalog.mkdir()
            conf=root/"api.conf";conf.write_text("example")
            for name in (*m.SERVICES,*m.TEMPLATES):
                (unit/name).write_text("managed")
            def system(*args):
                events.append(args)
                return {"is-enabled":"enabled","is-active":"active"}.get(args[0],"")
            with patch.multiple(m,STATE=state,UNIT=unit,LOCAL=local,CATALOG=catalog,API_CONF=conf), \
                 patch.object(m,"single_scope",return_value=standalone),patch.object(m,"verify_payload"), \
                 patch.object(m,"unit_preflight",return_value=b"worker"),patch.object(m,"validate_ct",return_value=self.raw), \
                 patch.object(m,"registry",return_value=b"registry"),patch.object(m,"system",side_effect=system), \
                 patch.object(m,"pct",side_effect=lambda *a:events.append(a)),patch.object(m,"paused"), \
                 patch.object(m,"active_instances",return_value=""),patch.object(m.cm,"local_writer_lock",side_effect=lambda p:nullcontext()), \
                 patch.object(m,"snapshot",return_value=self.record["snapshot"]),patch("builtins.input",return_value="PREPARE"), \
                 patch.object(m,"state_path",side_effect=lambda:state):
                m.prepare("110")
            self.assertTrue((state/"original.tar").is_file())
            record=json.loads((state/"state.json").read_bytes())
            self.assertEqual((record["phase"],record["ctid"],record["node"]),("prepared","110","node-a"))
            self.assertLess(events.index(("disable","--now",m.API,*m.SOCKETS)),events.index(("disable","--now",m.WORKER)))
            self.assertEqual((state/"nodes.json").read_bytes(),self.raw)

    def test_activation_orders_smoke_before_worker(self):
        self.do_apply()

    def test_failed_smoke_restores_config_and_keeps_worker_paused(self):
        self.do_apply(smoke_fails=True)

    def test_worker_start_failure_does_not_rollback(self):
        self.do_apply(worker_fails=True)

    def do_apply(self,smoke_fails=False,worker_fails=False):
        events=[]
        worker=b"ExecStart=/usr/bin/python3 "+m.ORIGINAL+b"\n"
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            drop=root/"broker.d"
            state=root/"state";state.mkdir()
            (state/"registered-nodes.json").write_bytes(b"")
            unit=root/"worker.service";unit.write_bytes(worker)
            def system(*args):
                events.append(args)
                if worker_fails and args==("enable","--now",m.WORKER):
                    raise m.cm.ConfigError("worker-failed")
                return "active"
            def smoke(*args):
                events.append(("smoke",))
                if smoke_fails:
                    raise m.cm.ConfigError("smoke-failed")
            current_web=[self.raw]
            def pct(*args):
                events.append(args)
                if args[1:]==("cat",m.WEB):
                    return current_web[0]
            def put_web(ctid,raw):
                current_web[0]=raw
                events.append(("web", json.loads(raw).get("enable_cluster_effects",False)))
            def transact(msg):
                if msg["command"]=="check":
                    return {"ok":True,"mode":"clustered","node":"node-a"}
                return {"errors":[],"operations":[]}
            phases=[]
            with patch.multiple(m,STATE=state,UNIT=root,DROP=drop), \
                 patch.object(m,"WORKER","worker.service"), \
                 patch.object(m,"read_state",return_value=dict(self.record)), \
                 patch.object(m,"verify_saved",return_value=(self.scope,self.raw,worker)), \
                 patch.object(m.ct,"transact",side_effect=transact), \
                 patch("builtins.input",return_value="MIGRATE"), \
                 patch.object(m,"save_state",side_effect=lambda r:phases.append(r["phase"])), \
                 patch.object(m,"system",side_effect=system), \
                 patch.object(m,"pct",side_effect=pct), \
                 patch.object(m,"put_web",side_effect=put_web), \
                 patch.object(m,"verify_cluster_http",side_effect=smoke), \
                 patch.object(m,"single_scope",return_value=self.scope), \
                 patch.object(m,"snapshot",return_value=self.record["snapshot"]), \
                 patch.object(m,"registry",return_value=b""), \
                 patch.object(m,"private_read",side_effect=lambda p:p.read_bytes()), \
                 patch.object(m,"active_instances",return_value=""):
                if smoke_fails or worker_fails:
                    with self.assertRaises(m.cm.ConfigError):
                        m.apply("110")
                else:
                    m.apply("110")
                start=("enable","--now",m.WORKER)
            if smoke_fails:
                self.assertNotIn(start,events)
                self.assertEqual(unit.read_bytes(),worker)
                self.assertFalse(drop.exists())
                self.assertIn(("web",False),events)
                self.assertEqual(phases,["activating","prepared"])
            else:
                self.assertLess(events.index(("smoke",)),events.index(start))
                self.assertIn(m.CLUSTERED,unit.read_bytes())
                self.assertTrue(drop.exists())
                self.assertNotIn(("web",False),events)
                self.assertEqual(phases,["activating"] if worker_fails else ["activating","completed"])

    def test_cancel_rejects_clustered_node(self):
        with patch.object(m,"read_state",return_value=self.record), \
             patch.object(m,"verify_saved",side_effect=m.cm.ConfigError("not-standalone")), \
             patch.object(m,"start_standalone") as start:
            with self.assertRaises(m.cm.ConfigError):
                m.cancel("110")
            start.assert_not_called()


if __name__=="__main__":
    unittest.main()
