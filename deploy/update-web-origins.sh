#!/usr/bin/env bash
# Update only the WebApp origin gate and its config, preserving node registration.
set -Eeuo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
usage() {
  cat <<'HELP'
Usage: update-web-origins.sh CTID --list
       update-web-origins.sh CTID --add ORIGIN [ORIGIN ...]
       update-web-origins.sh CTID --remove ORIGIN [ORIGIN ...]
       update-web-origins.sh CTID --replace ORIGIN [ORIGIN ...]
       update-web-origins.sh CTID ORIGIN [ORIGIN ...]  (legacy code/config update)
Origins must be exact HTTP(S) origins, without trailing slashes.
HELP
}
if [[ ${1:-} == --help ]]; then usage; exit 0; fi
[[ $EUID == 0 && $# -ge 2 && $1 =~ ^[1-9][0-9]{2,8}$ ]] || { usage >&2; exit 2; }
ct=$1; shift
mode=legacy
case "$1" in
  --list|--add|--remove|--replace) mode=$1; shift ;;
  --*) usage >&2; exit 2 ;;
esac
if [[ $mode == --list ]]; then
  [[ $# == 0 ]] || { usage >&2; exit 2; }
else
  [[ $# -ge 1 && $# -le 8 ]] || { usage >&2; exit 2; }
fi
sha256sum -c deploy/SHA256SUMS
# Serialize origin changes on the host (including the legacy updater).
exec 9>"/run/lock/pveshare-web-origins-$ct.lock"
flock -n 9 || { echo 'Another origin update is running.' >&2; exit 1; }
conf=$(pct config "$ct")
grep -qx 'tags: pveshare-web-bootstrap' <<<"$conf"
grep -qx 'hostname: pveshare-web' <<<"$conf"
grep -qx 'unprivileged: 1' <<<"$conf"
[[ $(pct status "$ct") == 'status: running' ]]

# Routine origin changes use the installed runtime and do not overwrite code.
if [[ $mode != legacy ]]; then
  js=$(cat <<'JS'
import fs from 'node:fs';
import {dirname, join} from 'node:path';
import {pathToFileURL} from 'node:url';

const [path, writerPath, backupRoot, mode, ...requested] = process.argv.slice(1);
function fail(message) { throw new Error(message); }
function validate(origins) {
  if (!Array.isArray(origins) || origins.length < 1 || origins.length > 8 ||
      new Set(origins).size !== origins.length) fail('Expected 1–8 distinct origins.');
  for (const value of origins) {
    if (typeof value !== 'string' || value.includes('*')) fail('Invalid origin.');
    const url = new URL(value);
    if (!['http:', 'https:'].includes(url.protocol) || url.origin !== value || url.port === '0')
      fail('Use exact HTTP(S) origins without credentials, paths, or default ports.');
  }
}
const stat = fs.lstatSync(path);
if (!stat.isFile() || stat.uid !== process.getuid()) fail('Expected an administrator-owned WebApp config file.');
const original = fs.readFileSync(path);
const cfg = JSON.parse(original);
if (cfg.enable_writes !== true || cfg.transport !== 'http') fail('Expected enabled HTTP writes.');
if (Object.hasOwn(cfg, 'write_origins') && Object.hasOwn(cfg, 'write_origin'))
  fail('Ambiguous origin configuration.');
const current = Object.hasOwn(cfg, 'write_origins') ? cfg.write_origins : [cfg.write_origin];
validate(current);
if (mode === '--list') {
  if (requested.length) fail('List accepts no origins.');
  console.log(current.join('\n'));
} else {
  validate(requested);
  let next;
  if (mode === '--add') next = [...new Set([...current, ...requested])];
  else if (mode === '--remove') next = current.filter(origin => !requested.includes(origin));
  else if (mode === '--replace') next = requested;
  else fail('Unknown operation.');
  validate(next);
  if (JSON.stringify(current) === JSON.stringify(next)) {
    console.log('UNCHANGED');
    console.log(current.join('\n'));
  } else {
    delete cfg.write_origin;
    cfg.write_origins = next;
    const stage = fs.mkdtempSync(join(dirname(path), '.origins-'));
    try {
      const candidate = join(stage, 'nodes.json');
      fs.writeFileSync(candidate, JSON.stringify(cfg, null, 2) + '\n', {mode: 0o600, flag: 'wx'});
      // Verify the candidate against the actual installed origin gate before activation.
      const {loadWriter} = await import(pathToFileURL(writerPath));
      const writer = loadWriter(stage, () => null);
      if (!writer || typeof writer.allowsOrigin !== 'function' ||
          !next.every(origin => writer.allowsOrigin(origin)) ||
          current.some(origin => !next.includes(origin) && writer.allowsOrigin(origin)))
        fail('Installed writer does not support this allowlist; use the legacy updater first.');
      fs.chownSync(candidate, stat.uid, stat.gid);
      fs.chmodSync(candidate, stat.mode & 0o777);
      if (!fs.readFileSync(path).equals(original)) fail('Config changed concurrently; retry.');
      const backup = fs.mkdtempSync(join(backupRoot, 'pveshare-web-origins.'));
      fs.writeFileSync(join(backup, 'nodes.json'), original, {mode: 0o600, flag: 'wx'});
      fs.renameSync(candidate, path);
      console.log('CHANGED');
      console.log('Backup (inside WebApp CT): ' + join(backup, 'nodes.json'));
      console.log('Allowed origins:\n' + next.join('\n'));
    } finally {
      fs.rmSync(stage, {recursive: true, force: true});
    }
  }
}
JS
)
  result=$(pct exec "$ct" -- node --input-type=module -e "$js" \
    /etc/pveshare-web/nodes.json /opt/pveshare-web/dashboard/write-client.mjs /root "$mode" "$@")
  printf '%s\n' "$result"
  if [[ $result == CHANGED$'\n'* ]]; then
    pct exec "$ct" -- rc-service pveshare-web restart || {
      echo 'Restart failed. Inspect the service and restore the reported backup if necessary.' >&2
      exit 1
    }
    pct exec "$ct" -- rc-service pveshare-web status
  fi
  exit 0
fi

# Legacy invocation: upgrade the origin gate code as well as replacing its config.
backup=$(mktemp -d /root/pveshare-web-origins.XXXXXX)
pct pull "$ct" /etc/pveshare-web/nodes.json "$backup/nodes.json"
pct pull "$ct" /opt/pveshare-web/dashboard/server.mjs "$backup/server.mjs"
pct pull "$ct" /opt/pveshare-web/dashboard/write-client.mjs "$backup/write-client.mjs"
chmod 600 "$backup/"*
python3 - "$backup/nodes.json" "$backup/new-nodes.json" "$@" <<'PY'
import json, sys, urllib.parse
src,dst,*origins=sys.argv[1:]
assert len(set(origins))==len(origins)
for origin in origins:
    o=urllib.parse.urlsplit(origin)
    assert o.scheme in ("http","https") and o.hostname and not o.username and not o.password and not o.path and not o.query and not o.fragment
    assert o.port is None or (1<=o.port<=65535 and o.port!=(443 if o.scheme=="https" else 80))
    assert origin==o.scheme+"://"+o.netloc and o.netloc==o.netloc.lower() and not any(c.isspace() for c in origin) and "*" not in origin
with open(src) as f: cfg=json.load(f)
assert cfg.get("enable_writes") is True and cfg.get("transport")=="http"
cfg.pop("write_origin",None)
cfg["write_origins"]=origins
with open(dst,"w") as f: json.dump(cfg,f)
PY
echo "Original WebApp files/config backed up in $backup"
trap 'echo "Update interrupted; backups retained at $backup. Inspect CT service before retrying." >&2' ERR
pct exec "$ct" -- rc-service pveshare-web stop
for f in server.mjs write-client.mjs; do
  pct push "$ct" "webapp/$f" "/opt/pveshare-web/dashboard/$f" --perms 0644
done
pct push "$ct" "$backup/new-nodes.json" /etc/pveshare-web/nodes.json --perms 0640
pct exec "$ct" -- sh -ec 'chown root:root /opt/pveshare-web/dashboard/server.mjs /opt/pveshare-web/dashboard/write-client.mjs; chown root:pveshare-web /etc/pveshare-web/nodes.json; chmod 640 /etc/pveshare-web/nodes.json; su -s /bin/sh -c "node --input-type=module -e '\''import {loadWriter} from \"/opt/pveshare-web/dashboard/write-client.mjs\"; loadWriter(undefined,()=>null);'\''" pveshare-web; rc-service pveshare-web start'
echo "WebApp restarted; allowed origins: $*"
