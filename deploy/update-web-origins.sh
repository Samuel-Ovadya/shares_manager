#!/usr/bin/env bash
# Update only the WebApp origin gate and its config, preserving node registration.
set -Eeuo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
[[ $EUID == 0 && $# -ge 2 && $# -le 9 && $1 =~ ^[1-9][0-9]{2,8}$ ]] || {
  echo 'Usage: update-web-origins.sh CTID ORIGIN [ORIGIN ...]' >&2; exit 2;
}
ct=$1; shift
sha256sum -c deploy/SHA256SUMS
conf=$(pct config "$ct")
grep -qx 'tags: pveshare-web-bootstrap' <<<"$conf"
grep -qx 'hostname: pveshare-web' <<<"$conf"
grep -qx 'unprivileged: 1' <<<"$conf"
[[ $(pct status "$ct") == 'status: running' ]]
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
