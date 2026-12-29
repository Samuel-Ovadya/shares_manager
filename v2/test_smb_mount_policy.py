"""Isolated CLI mount behavior; never invokes mount, Proxmox or a NAS."""
from pathlib import Path
import subprocess
import tempfile
import unittest

CLI = Path(__file__).resolve().parent / "pve_share_manager.sh"


class MountPolicyTests(unittest.TestCase):
    def run_mount(self, already_mounted=False):
        src = CLI.read_text()
        start = src.index("mount_share_core() (")
        end = src.index("\nget_mount_pids()", start)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "target").mkdir()
            (root / "credential").touch()
            fake = r'''
set -eu
root=$1
already_mounted=$2
MUTATION_META=""
acquire_attachment_lock() { :; }
install_dependencies() { :; }
load_share_config() { SHARE_ID=id; DSM_IP=nas.example.test; SHARE_NAME=work; MOUNT_POINT="$root/target"; }
report_resource() { :; }
share_credentials_path() { printf '%s\n' "$root/credential"; }
verify_share_mount() { :; }
log() { :; }
err() { printf '%s\n' "$*" >&2; }
mountpoint() { if [[ $already_mounted == 1 ]]; then return 0; else return 32; fi; }
mount() { printf '%s\n' "$@" > "$root/mount-argv"; }
'''
            subprocess.run(["bash", "-c", fake + src[start:end] + "\nmount_share_core work",
                            "_", tmp, str(int(already_mounted))], check=True)
            capture = root / "mount-argv"
            return capture.read_text().splitlines() if capture.exists() else []

    def test_new_mount_uses_shared_modes(self):
        argv = self.run_mount()
        self.assertEqual(argv[:3], ["-t", "cifs", "//nas.example.test/work"])
        self.assertEqual(argv[4], "-o")
        opts = argv[5].split(",")
        self.assertIn("uid=0", opts)
        self.assertIn("gid=0", opts)
        self.assertIn("file_mode=0666", opts)
        self.assertIn("dir_mode=0777", opts)
        self.assertIn("vers=3.0", opts)
        self.assertNotIn("noperm", opts)
        self.assertNotIn("remount", opts)

    def test_existing_mount_is_not_remounted(self):
        self.assertEqual(self.run_mount(already_mounted=True), [])


if __name__ == "__main__":
    unittest.main()
