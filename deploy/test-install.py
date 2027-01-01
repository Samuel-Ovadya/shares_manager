import sys
"""Local regression checks; does not touch systemd, Proxmox or a NAS."""
import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch, Mock
import json

ROOT = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("http_smoke", ROOT / "http-smoke-client.py")
client = importlib.util.module_from_spec(spec)
spec.loader.exec_module(client)


class PreflightTests(unittest.TestCase):
    def test_absent_and_present_units(self):
        script = r'''
set -eu
source "$1"
scenario=$2
unit=$3
systemctl() {
    case "$1" in
        list-unit-files)
            # Simulate systemd 257: filtered empty results exit 1.
            [[ $# == 3 && $scenario != error ]] || return 1
            echo 'unrelated.service enabled'
            echo "${unit}.extra enabled"
            if [[ $scenario == installed ]]; then echo "$unit enabled"; fi
            if [[ $scenario == instance_file ]]; then echo 'pveshare-api-broker@4.service enabled'; fi ;;
        list-units)
            [[ $# == 5 && $scenario != loaderror ]] || return 1
            echo 'unrelated.service loaded active running'
            if [[ $scenario == loaded ]]; then echo "$unit loaded active running"; fi
            if [[ $scenario == instance_loaded ]]; then echo 'pveshare-api-broker@4.service loaded active running'; fi ;;
        *) return 99 ;;
    esac
}
absent_unit "$unit"
'''
        for unit in ("pveshare-api-broker@.service", "pveshare-api.service"):
            for scenario in ("absent", "installed", "loaded", "error", "loaderror", "instance_file", "instance_loaded"):
                result = subprocess.run(["bash", "-c", script, "_", str(ROOT/"unit-preflight.sh"), scenario, unit])
                self.assertEqual(result.returncode == 0, scenario == "absent" or (scenario.startswith("instance_") and "@." not in unit), (unit, scenario))


class PermissionUpgradeTests(unittest.TestCase):
    def test_legacy_share_apply_is_not_a_general_checksum_bypass(self):
        script = (ROOT / "update-share-permissions.sh").read_text()
        function = next(line for line in script.splitlines()
                        if line.startswith("recognized(){"))
        start = script.index("    if [[ $f == share_apply.py ]]; then")
        end = script.index("\n  done", start)
        block = script[start:end]
        setup = r'''set -eu
f=$1
actual=$2
host=/installed
host_old=(old)
i=0
sha() {
    if [[ $1 == /installed/* ]]; then echo "$actual"; else echo new; fi
}
'''
        legacy = "66724cc34b21e53274121105da9dd18a53aed8754d2ab2943254e1285ed33cd1"
        for filename in ("share_apply.py", "attachment_apply.py"):
            for installed in ("old", "new", legacy, "unknown"):
                result = subprocess.run(
                    ["bash", "-c", setup + function + "\n" + block, "_",
                     filename, installed], capture_output=True, text=True)
                expected = installed in ("old", "new") or (
                    filename == "share_apply.py" and installed == legacy)
                self.assertEqual(result.returncode == 0, expected,
                                 (filename, installed, result.stderr))


class BootstrapTests(unittest.TestCase):
    def test_runtime_ram_default_and_supported_overrides(self):
        script = (ROOT.parent / "webapp/install-webapp-lxc.sh").read_text()
        start = script.index('read -rp "Runtime RAM in MiB')
        end = script.index('read -rp "Root filesystem GiB', start)
        block = script[start:end]
        self.assertIn("[256]", block)
        setup = r'''set -eu
die() { echo "$*"; exit 1; }
selection=$1
read() { printf -v ram '%s' "$selection"; }
'''
        for selection, expected in (("", "256"), ("64", "64"), ("128", "128"),
                                    ("256", "256"), ("512", "512"), ("32", None)):
            result = subprocess.run(
                ["bash", "-c", setup + block + '\nprintf "%s" "$ram"', "_", selection],
                capture_output=True, text=True)
            if expected is None:
                self.assertNotEqual(result.returncode, 0)
            else:
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, expected)

    def test_native_create_has_scoped_umask(self):
        # Execute the actual creation block with a fake pct, never a real guest.
        script = (ROOT.parent / "webapp/install-webapp-lxc.sh").read_text()
        start = script.index("(\n    umask 022\n")
        end = script.index("\npct start", start)
        block = script[start:end]
        setup = r'''set -eu
umask 077
id=110 volume=template bootstrap_ram=256 root_storage=local-lvm disk=2 net=dhcp tag=pveshare-web-bootstrap
pct() {
    [[ $1 == create && $(umask) == 0022 ]]
}
'''
        subprocess.run(["bash", "-c", setup + block + '\n[[ $(umask) == 0077 ]]'], check=True)


    def test_network_wait_retries_and_times_out(self):
        script = (ROOT.parent / "webapp/install-webapp-lxc.sh").read_text()
        block = script[script.index("wait_for_network() {"):script.index("finish_bootstrap() {")]
        setup = r'''set -eu
count=0
timeout() {
    [[ $1 == 5s && $2 == pct && $3 == exec && $4 == 110 ]] || return 99
    count=$((count+1))
    [[ $count -ge $ready ]]
}
sleep() { [[ $1 == 5 ]]; }
pass() { :; }
die() { echo "$*"; exit 1; }
'''
        for ready, expected in [(3, 0), (25, 1)]:
            result = subprocess.run(["bash", "-c", setup + block + f"\nready={ready}\nwait_for_network 110\n[[ $count == 3 ]]"], capture_output=True, text=True)
            self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
            if expected:
                self.assertIn("(24/24)", result.stdout)


    def test_dashboard_directories_are_traversable_with_private_umask(self):
        script = (ROOT / "install.sh").read_text()
        commands = "\n".join(line for line in script.splitlines()
                             if line.startswith('pct exec "$ct" -- mkdir'))
        self.assertEqual(len(commands.splitlines()), 2)
        setup = r'''set -eu
umask 077
ct=110
pct() {
    [[ $1 == exec && $2 == 110 && $3 == -- && $4 == mkdir ]]
    shift 3
    mkdir "$2" "$3" "$base$4"
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "opt/pveshare-web").mkdir(parents=True)
            subprocess.run(["bash", "-c", "base=$1\n"+setup+commands, "_", tmp], check=True)
            for rel in ("opt/pveshare-web/dashboard", "opt/pveshare-web/dashboard/public"):
                self.assertEqual((Path(tmp)/rel).stat().st_mode & 0o777, 0o755)

    def test_fresh_browser_origin_requires_https(self):
        script=(ROOT/"install.sh").read_text()
        payload=script.split("<<'PY'\n",1)[1].split("\nPY\n",1)[0]
        for origin,node_only,expected in [
                ("https://shares.example.test","0",True),
                ("http://shares.example.test","0",False),
                ("https://shares.example.test,https://shares.example.test:444","0",True),
                ("https://shares.example.test,http://shares.example.test:8080","0",False),
                ("http://10.77.0.2:8080","1",True)]:
            with self.subTest(origin=origin,node_only=node_only),tempfile.TemporaryDirectory() as tmp:
                result=subprocess.run([sys.executable,"-c",payload,"10.77.0.1","10.77.0.2","fixture-node",
                    origin,tmp,"clustered" if node_only=="1" else "standalone","https://machine.example.test",
                    "--flexible",node_only],capture_output=True,text=True)
                self.assertEqual(result.returncode==0,expected,result.stderr)


class ClientTests(unittest.TestCase):
    def test_validated_address_and_bound_http(self):
        cfg = "PVESHARE_API_CLIENT=10.0.0.3\nPVESHARE_API_BIND=10.0.0.2\n"
        with patch.object(client.Path, "read_text", return_value=cfg), patch.object(
            client.subprocess, "check_output", return_value="  inet 10.0.0.3/24\n"
        ):
            c = client.Client("112", "node-a", "https://shares.example")
        response = Mock(status=200)
        response.read.return_value = b'{"ok":true,"shares":[]}'
        with patch.object(client.http.client, "HTTPConnection") as make:
            make.return_value.getresponse.return_value = response
            self.assertEqual(c.op("catalog")["shares"], [])
            make.assert_called_once_with("10.0.0.3", 8080, timeout=90, source_address=("10.0.0.2", 0))
            args, kwargs = make.return_value.request.call_args
            self.assertEqual(args, ("POST", "/api/v1/ops"))
            self.assertEqual(json.loads(kwargs["body"]), {"node":"node-a", "command":"catalog"})
            self.assertEqual(kwargs["headers"]["Origin"], "https://shares.example")
            make.return_value.close.assert_called_once()
        with patch.object(client.Path, "read_text", return_value=cfg), patch.object(
            client.subprocess, "check_output", return_value="inet 10.0.0.4/24\n"
        ):
            with self.assertRaises(AssertionError):
                client.Client("112", "node-a", "https://shares.example")

    def test_smoke_read_and_origin_rejection(self):
        c = Mock(node="node-a", headers={"Origin":"https://shares.example"})
        c.call.side_effect = [{"configured":True,"write_enabled":True}, {"nodes":[{"node":"node-a","current":True}]}]
        c.request.side_effect = [(200,b"Share inventory"),(403,b"")]
        c.op.return_value = {"shares":[]}
        client.smoke(c, "read")
        c.op.assert_called_once_with("catalog")
        self.assertEqual(c.request.call_args.args[2]["Origin"], "http://wrong.invalid")


    def test_reuse_only_decommissioned_test_share(self):
        sid = "a" * 32
        c = Mock(node="node-a")
        record = {"id":sid, "name":"docker", "server":"203.0.113.6",
                  "revision":3, "distribution":"selected-nodes",
                  "nodes":{"node-a":{"mount_policy":"on-demand"}}}
        c.op.return_value = {"shares":[record]}
        share = {"id":sid,"registration":"absent","service_enabled":None,"desired_revision":3}
        attached = {"share_id":sid,"registration":"not-observed","configured":None,
                    "service_enabled":None,"desired_attached":False,"startup_enabled":False}
        view = {"node":"node-a","current":True,"complete_for_absence":True,
                "catalog_matches":True,"shares":[share],"attachments":[attached]}
        c.call.return_value = {"mode":"standalone","nodes":[view]}
        self.assertEqual(client.check_reuse(c,sid,"docker","203.0.113.6")["revision"],3)
        with self.assertRaises(AssertionError):
            client.check_reuse(c,sid,"other","203.0.113.6")
        for item,key,value in [(share,"registration","present"),(view,"current",False),
                               (attached,"desired_attached",True),(attached,"registration","present")]:
            old=item[key]
            item[key]=value
            with self.assertRaises(AssertionError):
                client.check_reuse(c,sid,"docker","203.0.113.6")
            item[key]=old


if __name__ == "__main__":
    unittest.main()
