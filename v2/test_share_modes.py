"""Isolated share parser/registration/mount-argument regression tests.

All paths are temporary; no mount, guest, systemd or Proxmox calls are made.
"""
import subprocess
import tempfile
import unittest
from pathlib import Path

CLI = Path(__file__).with_name("pve_share_manager.sh")


class ShareModes(unittest.TestCase):
    def test_modes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = CLI.read_text()
            self.assertTrue(source.endswith('main "$@"\n'))
            script = root / "functions.sh"
            script.write_text(source.removesuffix('main "$@"\n'))
            result = subprocess.run(["bash", "-c", r'''
source "$1"
CONFIG_DIR=$2/shares
CREDENTIALS_DIR=$2/creds
LOCK_DIR=$2/locks
MOUNT_BASE=$2/mnt
SYSTEMD_DIR=$2/system
mkdir -p "$CONFIG_DIR" "$CREDENTIALS_DIR" "$LOCK_DIR" "$MOUNT_BASE" "$SYSTEMD_DIR"
install_dependencies() { :; }
create_systemd_service() { :; }
mountpoint() { return 32; }
# This fixture isolates shell parsing; Python mount preflight is tested separately.
mount_preflight_modes() { printf "%s %s\n" "$FILE_MODE" "$DIR_MODE"; }
mount() { printf '%s\n' "$@" > "$CAPTURE"; return 1; }
# No command may use a real mount or service.
systemctl() { return 99; }
CAPTURE=$2/mount-args
a=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
b=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
register() {
  local id=$1 name=$2; shift 2
  printf 'test-only\n' | add_share --id "$id" --name "$name" --dsm-ip nas --username test --password-stdin "$@"
}
register "$a" scripts --file-mode 0766 --dir-mode 0750 || exit 10
register "$b" work || exit 11
ca=$CONFIG_DIR/$a.conf
cb=$CONFIG_DIR/$b.conf
grep -qx FILE_MODE=0766 "$ca" && grep -qx DIR_MODE=0750 "$ca" || exit 12
# Legacy files without modes retain established defaults after custom reads.
sed -i '/^FILE_MODE=/d; /^DIR_MODE=/d' "$cb"
read_record "$ca" share && [[ $FILE_MODE == 0766 && $DIR_MODE == 0750 ]] || exit 13
read_record "$cb" share && [[ $FILE_MODE == 0666 && $DIR_MODE == 0777 ]] || exit 14
# Restore a single custom field, matching deployed legacy records.
sed -i '/^DIR_MODE=/d' "$ca"
read_record "$ca" share && [[ $FILE_MODE == 0766 && $DIR_MODE == 0777 ]] || exit 15
inventory_records list > "$2/inventory"
python3 - "$2/inventory" <<'PYCHECK' || exit 16
import sys
parts=open(sys.argv[1],"rb").read().split(b"\0")
assert parts.count(b"S")==2 and b"E" not in parts
PYCHECK
mount_share_core "$a" && exit 17
grep -q 'file_mode=0766,dir_mode=0777,' "$CAPTURE" || exit 18
mount_share_core "$b" && exit 19
grep -q 'file_mode=0666,dir_mode=0777,' "$CAPTURE" || exit 20
# Overwrite credentials without changing the existing mode; also read a
# different share during the collision scan to catch globals leaking.
register "$a" scripts --overwrite || exit 21
grep -qx FILE_MODE=0766 "$ca" && grep -qx DIR_MODE=0777 "$ca" || exit 22
register "$a" scripts --overwrite --dir-mode 750 || exit 23
grep -qx FILE_MODE=0766 "$ca" && grep -qx DIR_MODE=0750 "$ca" || exit 24
cp "$ca" "$2/valid"
for bad in '' 0788 1777 '0777,uid=1000'; do
  cp "$2/valid" "$ca"
  sed -i '/^FILE_MODE=/d' "$ca"
  printf 'FILE_MODE=%s\n' "$bad" >> "$ca"
  read_record "$ca" share && exit 25
  rm -f "$CAPTURE"
  mount_share_core "$a" && exit 26
  [[ ! -e "$CAPTURE" ]] || exit 27
done
cp "$2/valid" "$ca"
printf 'FILE_MODE=0666\n' >> "$ca"
read_record "$ca" share && exit 28
cp "$2/valid" "$ca"
printf 'EXTRA=1\n' >> "$ca"
read_record "$ca" share && exit 29
cp "$2/valid" "$ca"
register "$a" scripts --overwrite --file-mode '0777,uid=1' && exit 30
cmp "$ca" "$2/valid" || exit 31
exit 0
''', "bash", str(script), str(root)], text=True, capture_output=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
