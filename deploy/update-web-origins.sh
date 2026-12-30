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
sha256sum --quiet -c deploy/SHA256SUMS
# Bound container operations; never pass stdin or the host lock to the CT.
pct() { timeout 30s pct "$@" </dev/null 9>&-; }
# Serialize origin changes on the host (including the legacy updater).
exec 9>"/run/lock/pveshare-web-origins-$ct.lock"
flock -n 9 || { echo 'Another origin update is running.' >&2; exit 1; }
trap 'flock -u 9' EXIT
conf=$(pct config "$ct")
grep -qx 'tags: pveshare-web-bootstrap' <<<"$conf"
grep -qx 'hostname: pveshare-web' <<<"$conf"
grep -qx 'unprivileged: 1' <<<"$conf"
[[ $(pct status "$ct") == 'status: running' ]]

# Routine changes use host Python; the CT only receives the updated config.
if [[ $mode != legacy ]]; then
  backup=$(mktemp -d /root/pveshare-web-origins.XXXXXX)
  keep_backup=0
  trap 'if [[ $keep_backup == 0 ]]; then rm -rf -- "$backup"; fi; flock -u 9' EXIT
  path=/etc/pveshare-web/nodes.json
  pct pull "$ct" "$path" "$backup/nodes.json"
  chmod 600 "$backup/nodes.json"
  python3 - "$backup/nodes.json" "$backup/new-nodes.json" "$mode" "$@" <<'PY'
import ipaddress
import json
import re
import sys
from urllib.parse import urlsplit

src, dst, mode, *requested = sys.argv[1:]

def fail(message):
    raise SystemExit(message)

def validate(origins):
    if (not isinstance(origins, list) or not 1 <= len(origins) <= 8
            or any(not isinstance(x, str) for x in origins)
            or len(set(origins)) != len(origins)):
        fail("Expected 1–8 distinct origins.")
    for value in origins:
        try:
            if not value.isascii() or any(ord(c) <= 32 or ord(c) == 127 for c in value):
                raise ValueError()
            if any(c in value for c in "*\\%"):
                raise ValueError()
            o = urlsplit(value)
            if o.scheme not in ("http", "https") or not o.hostname:
                raise ValueError()
            host = o.hostname
            if ":" in host:
                host = "[" + ipaddress.IPv6Address(host).compressed + "]"
            else:
                if not re.fullmatch(r"[a-z0-9_.-]+", host):
                    raise ValueError()
                last = host.rstrip(".").rsplit(".", 1)[-1]
                if last.isdigit() or re.fullmatch(r"0x[0-9a-f]*", last):
                    if str(ipaddress.IPv4Address(host)) != host:
                        raise ValueError()
            port = o.port
            if port is not None and (port == 0 or port == (443 if o.scheme == "https" else 80)):
                raise ValueError()
            expected = o.scheme + "://" + host + (":" + str(port) if port is not None else "")
            if value != expected:
                raise ValueError()
        except ValueError:
            fail("Use exact HTTP(S) origins without credentials, paths, wildcards or default ports.")

with open(src, encoding="utf-8") as f:
    cfg = json.load(f)
if not isinstance(cfg, dict) or cfg.get("enable_writes") is not True or cfg.get("transport") not in ("http", "paired-https"):
    fail("Expected enabled node writes.")
if "write_origins" in cfg and "write_origin" in cfg:
    fail("Ambiguous origin configuration.")
current = cfg.get("write_origins", [cfg.get("write_origin")])
validate(current)
if mode == "--list":
    print("\n".join(current))
    sys.exit(0)
validate(requested)
if mode == "--add":
    next_origins = list(dict.fromkeys(current + requested))
elif mode == "--remove":
    next_origins = [x for x in current if x not in requested]
else:
    next_origins = requested
validate(next_origins)
if next_origins == current:
    print("UNCHANGED")
    print("\n".join(current))
    sys.exit(0)
# A singular config may belong to the old single-origin writer.
if "write_origins" not in cfg:
    if len(next_origins) != 1:
        fail("Legacy single-origin config; use the positional updater to upgrade first.")
    cfg["write_origin"] = next_origins[0]
else:
    cfg["write_origins"] = next_origins
with open(dst, "x", encoding="utf-8") as f:
    json.dump(cfg, f, indent=2, ensure_ascii=True, allow_nan=False)
    f.write("\n")
print("Allowed origins:\n" + "\n".join(next_origins))
PY
  [[ -f $backup/new-nodes.json ]] || exit 0
  keep_backup=1
  echo "Original config backed up on Proxmox: $backup/nodes.json"
  read -r original_hash _ < <(sha256sum "$backup/nodes.json")
  candidate="$path.$(basename "$backup").new"
  pct push "$ct" "$backup/new-nodes.json" "$candidate" --perms 0600
  # Replace in the same directory only if the original has not changed.
  # The CT image uses root:pveshare-web 0640 for nodes.json.
  pct exec "$ct" -- sh -ec '
    path=$1; candidate=$2; expected=$3
    trap "rm -f -- \"$candidate\"" EXIT
    test -f "$path" && test ! -L "$path"
    actual=$(sha256sum "$path")
    if [ "$actual" != "$expected  $path" ]; then
      echo "Config changed concurrently; retry." >&2
      exit 1
    fi
    chown root:pveshare-web "$candidate"
    chmod 640 "$candidate"
    mv -f -- "$candidate" "$path"
    rc-service pveshare-web restart
    rc-service pveshare-web status
  ' sh "$path" "$candidate" "$original_hash" || {
    echo "Update or restart failed; inspect the CT and backup before retrying." >&2
    exit 1
  }
  echo "WebApp restarted."
  exit 0
fi

# Legacy invocation: upgrade the origin gate code as well as replacing its config.
backup=$(mktemp -d /root/pveshare-web-origins.XXXXXX)
pct pull "$ct" /etc/pveshare-web/nodes.json "$backup/nodes.json"
pct pull "$ct" /opt/pveshare-web/dashboard/server.mjs "$backup/server.mjs"
pct pull "$ct" /opt/pveshare-web/dashboard/write-client.mjs "$backup/write-client.mjs"
pct pull "$ct" /opt/pveshare-web/dashboard/node-client.mjs "$backup/node-client.mjs"
if pct exec "$ct" -- test -f /opt/pveshare-web/dashboard/guest-agents.mjs; then pct pull "$ct" /opt/pveshare-web/dashboard/guest-agents.mjs "$backup/guest-agents.mjs"; fi
pct exec "$ct" -- sh -ec 'p=/opt/pveshare-web/dashboard/guest-agent.tar.gz; test ! -L "$p"; if test -e "$p"; then test -f "$p" && test "$(stat -c %u "$p")" = 0; fi'
if pct exec "$ct" -- test -f /opt/pveshare-web/dashboard/guest-agent.tar.gz; then pct pull "$ct" /opt/pveshare-web/dashboard/guest-agent.tar.gz "$backup/previous-guest-agent.tar.gz"; fi
bash deploy/build-guest-agent-bundle.sh "$backup/guest-agent.tar.gz"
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
for f in server.mjs node-client.mjs write-client.mjs guest-agents.mjs; do
  pct push "$ct" "webapp/$f" "/opt/pveshare-web/dashboard/$f" --perms 0644
done
pct push "$ct" "$backup/guest-agent.tar.gz" /opt/pveshare-web/dashboard/guest-agent.tar.gz --perms 0644
pct push "$ct" "$backup/new-nodes.json" /etc/pveshare-web/nodes.json --perms 0640
pct exec "$ct" -- sh -ec 'chown root:root /opt/pveshare-web/dashboard/server.mjs /opt/pveshare-web/dashboard/node-client.mjs /opt/pveshare-web/dashboard/write-client.mjs /opt/pveshare-web/dashboard/guest-agents.mjs /opt/pveshare-web/dashboard/guest-agent.tar.gz; chown root:pveshare-web /etc/pveshare-web/nodes.json; chmod 640 /etc/pveshare-web/nodes.json; rc-service pveshare-web start'
echo "WebApp restarted; allowed origins: $*"
