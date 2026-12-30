#!/usr/bin/env bash
# Explicit, offline pairing for the first secure transport batch.
# No guest, share or queue mutation; run only in a management maintenance window.
set -Eeuo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
[[ $EUID == 0 ]] || { echo 'Run on Proxmox as root.' >&2; exit 1; }
sha256sum --quiet -c deploy/SHA256SUMS
die(){ echo "$*" >&2; exit 1; }
identity=/etc/pveshare-api/paired
unit=pveshare-api.service
case "${1:-}" in
  prepare-node)
    [[ $# == 1 ]] || die 'Usage: paired-node-transport.sh prepare-node'
    [[ -d /etc/pveshare-api && ! -L /etc/pveshare-api && $(stat -c '%u:%a' /etc/pveshare-api) == 0:700 ]] || die 'Unexpected API config directory.'
    [[ ! -e $identity && ! -L $identity ]] || die 'Existing identity; do not overwrite.'
    command -v openssl >/dev/null
    work=$(mktemp -d /etc/pveshare-api/.pair.XXXXXX)
    exportfile=$(mktemp /root/pveshare-node-pair.XXXXXX)
    trap 'rm -rf -- "$work"; rm -f -- "$exportfile"' EXIT
    openssl req -x509 -newkey rsa:2048 -nodes -sha256 -days 825 \
      -subj /CN=pveshare-node.invalid -addext subjectAltName=DNS:pveshare-node.invalid \
      -addext basicConstraints=critical,CA:FALSE \
      -addext keyUsage=critical,digitalSignature,keyEncipherment \
      -addext extendedKeyUsage=serverAuth \
      -keyout "$work/node.key" -out "$work/node.crt" >/dev/null 2>&1
    chmod 600 "$work/node.key" "$work/node.crt"
    /usr/bin/python3 -I - "$work" "$exportfile" <<'PY'
import hashlib, ipaddress, json, pathlib, re, secrets, sys
work, out = map(pathlib.Path, sys.argv[1:])
p = pathlib.Path("/etc/pveshare-api/api.conf")
s = p.lstat()
if not p.is_file() or p.is_symlink() or s.st_uid or s.st_mode & 0o022:
    raise SystemExit("Unsafe API config")
cfg = dict(line.split("=",1) for line in p.read_text().splitlines() if line)
node, host, port = cfg["PVESHARE_API_NODE"], cfg["PVESHARE_API_BIND"], int(cfg["PVESHARE_API_PORT"])
ip = ipaddress.IPv4Address(host)
if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}", node) or not 1024 <= port <= 65535 or not any(ip in ipaddress.ip_network(n) for n in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")):
    raise SystemExit("Invalid node endpoint")
token = secrets.token_hex(32)
(work/"token.sha256").write_text(hashlib.sha256(token.encode()).hexdigest()+"\n")
out.write_text(json.dumps({"node":node,"host":host,"port":port,"certificate":(work/"node.crt").read_text(),"token":token})+"\n")
PY
    chmod 600 "$work/token.sha256" "$exportfile"
    mv -T -- "$work" "$identity"
    trap - EXIT
    echo "Private pairing export: $exportfile"
    echo 'Transfer only via a trusted administrator channel. Do not publish or paste the file.'
    ;;
  activate-node)
    [[ $# == 1 ]] || die 'Usage: paired-node-transport.sh activate-node'
    [[ -d $identity && ! -L $identity && $(stat -c '%u:%a' "$identity") == 0:700 ]] || die 'Prepare identity first.'
    for f in node.crt node.key token.sha256; do
      [[ -f $identity/$f && ! -L $identity/$f && $(stat -c '%u:%a' "$identity/$f") == 0:600 ]] || die 'Unsafe identity artifact.'
    done
    [[ $(systemctl show "$unit" -p User --value) == pveshare-api && $(systemctl show "$unit" -p FragmentPath --value) == /etc/systemd/system/pveshare-api.service && -z $(systemctl show "$unit" -p DropInPaths --value) ]] || die 'Unexpected API service.'
    [[ $(systemctl show "$unit" -p ExecStart --value) == *"--enable-writes"* ]] && systemctl is-active --quiet pveshare-write-broker.socket || die 'Expected an existing write-enabled node API.'
    [[ -f /opt/pveshare-api/node_api_http.py && ! -L /opt/pveshare-api/node_api_http.py && $(stat -c %u /opt/pveshare-api/node_api_http.py) == 0 ]] || die 'Unexpected API code.'
    [[ ! -e /etc/systemd/system/$unit.d && ! -L /etc/systemd/system/$unit.d ]] || die 'Existing service override.'
    read -rp 'Stop management ingress, ensure idle operations and no concurrent admin changes. Type ACTIVATE: ' answer
    [[ $answer == ACTIVATE ]] || exit 1
    backup=$(mktemp -d /root/pveshare-paired-node-backup.XXXXXX)
    cp -p /opt/pveshare-api/node_api_http.py "$backup/"
    echo "Original code: $backup"
    trap 'echo "Node cutover interrupted. Inspect service and backup before retrying." >&2' ERR
    systemctl stop "$unit"
    install -o root -g root -m 0644 v2/node_api_http.py /opt/pveshare-api/node_api_http.py
    install -d -o root -g root -m 0755 /etc/systemd/system/$unit.d
    cat > /etc/systemd/system/$unit.d/paired.conf <<'UNIT'
[Service]
ExecStart=
ExecStart=/usr/bin/python3 -E -s -B /opt/pveshare-api/node_api_http.py --bind ${PVESHARE_API_BIND} --node ${PVESHARE_API_NODE} --port ${PVESHARE_API_PORT} --identity-dir ${CREDENTIALS_DIRECTORY} --enable-writes
LoadCredential=node.crt:/etc/pveshare-api/paired/node.crt
LoadCredential=node.key:/etc/pveshare-api/paired/node.key
LoadCredential=token.sha256:/etc/pveshare-api/paired/token.sha256
UNIT
    chmod 644 /etc/systemd/system/$unit.d/paired.conf
    systemctl daemon-reload
    systemctl start "$unit"
    echo 'Paired HTTPS selected; no HTTP fallback. Verify service status before WebApp cutover.'
    ;;
  activate-web)
    [[ $# -ge 3 && $# -le 10 && $2 =~ ^[1-9][0-9]{2,8}$ ]] || die 'Usage: paired-node-transport.sh activate-web CTID PRIVATE_PAIR_FILE...'
    ct=$2; shift 2
    conf=$(pct config "$ct")
    grep -qx 'tags: pveshare-web-bootstrap' <<<"$conf"
    grep -qx 'hostname: pveshare-web' <<<"$conf"
    grep -qx 'unprivileged: 1' <<<"$conf"
    [[ $(pct status "$ct") == 'status: running' ]] || die 'CT not running.'
    backup=$(mktemp -d /root/pveshare-paired-web-backup.XXXXXX)
    cfg=/etc/pveshare-web/nodes.json
    dashboard=/opt/pveshare-web/dashboard
    pct exec "$ct" -- sh -ec 'test -f "$1" && test ! -L "$1" && test "$(stat -c %u "$1")" = 0; test ! -e "$1.paired-new" && test ! -L "$1.paired-new"; test ! -e /etc/pveshare-web/node-trust.json && test ! -L /etc/pveshare-web/node-trust.json; for f in server.mjs node-client.mjs write-client.mjs; do test -f "$2/$f" && test ! -L "$2/$f" && test "$(stat -c %u "$2/$f")" = 0; done' sh "$cfg" "$dashboard"
    pct pull "$ct" "$cfg" "$backup/nodes.json"
    if pct exec "$ct" -- test -f /var/lib/pveshare-web/registered-nodes.json; then
      pct pull "$ct" /var/lib/pveshare-web/registered-nodes.json "$backup/registered-nodes.json"
    fi
    for f in server.mjs node-client.mjs write-client.mjs; do pct pull "$ct" "$dashboard/$f" "$backup/$f"; done
    /usr/bin/python3 -I - "$backup" "$@" <<'PY'
import ipaddress,json,pathlib,re,sys
base=pathlib.Path(sys.argv[1])
cfg=json.loads((base/"nodes.json").read_text())
if cfg.get("transport")!="http" or cfg.get("enable_writes") is not True:
    raise SystemExit("Expected existing HTTP write deployment")
old=cfg["nodes"]
reg=base/"registered-nodes.json"
if cfg.get("registration",{}).get("enabled") is True and reg.exists():
    old=old+json.loads(reg.read_text())["nodes"]
nodes=[]; trust={}; addresses=set()
for value in sys.argv[2:]:
    p=pathlib.Path(value); st=p.lstat()
    if not p.is_file() or p.is_symlink() or st.st_uid or st.st_mode & 0o077 or st.st_size>16384:
        raise SystemExit("Unsafe pairing export")
    a=json.loads(p.read_text())
    node=a["node"]; ip=ipaddress.IPv4Address(a["host"]); port=a["port"]
    if set(a)!={"node","host","port","certificate","token"} or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}",node) or node in trust or (str(ip),port) in addresses or type(port) is not int or not 1024<=port<=65535 or not any(ip in ipaddress.ip_network(x) for x in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")) or not re.fullmatch(r"[0-9a-f]{64}",a["token"]) or not isinstance(a["certificate"],str) or len(a["certificate"])>8192:
        raise SystemExit("Invalid pairing export")
    nodes.append({"node":node,"host":str(ip),"port":port})
    trust[node]={"certificate":a["certificate"],"token":a["token"]}
    addresses.add((str(ip),port))
if not old or len({r["node"] for r in old})!=len(old) or {r["node"] for r in old}!=set(trust):
    raise SystemExit("Pair every existing node exactly once; no new members during cutover")
anchor=cfg.get("anchor") or old[0]["node"]
if anchor not in trust:raise SystemExit("Missing anchor")
cfg.update(transport="paired-https",nodes=nodes,anchor=anchor)
cfg.pop("registration",None)
(base/"new-nodes.json").write_text(json.dumps(cfg)+"\n")
(base/"node-trust.json").write_text(json.dumps({"schema_version":1,"nodes":trust})+"\n")
PY
    echo "Backup and private pairing material: $backup"
    read -rp 'Every node must already use paired HTTPS; management ingress paused, no concurrent edits. Type ACTIVATE: ' answer
    [[ $answer == ACTIVATE ]] || exit 1
    trap 'echo "WebApp cutover interrupted. Inspect backup and service before retrying." >&2' ERR
    pct exec "$ct" -- rc-service pveshare-web stop
    # Verify configuration did not change since collection before replacing it.
    expected=$(sha256sum "$backup/nodes.json" | cut -d' ' -f1)
    actual=$(pct exec "$ct" -- sha256sum "$cfg" | cut -d' ' -f1)
    [[ $actual == "$expected" ]] || die 'Configuration changed; WebApp remains stopped for inspection.'
    reg=/var/lib/pveshare-web/registered-nodes.json
    if [[ -f $backup/registered-nodes.json ]]; then
      expected=$(sha256sum "$backup/registered-nodes.json" | cut -d' ' -f1)
      actual=$(pct exec "$ct" -- sha256sum "$reg" | cut -d' ' -f1)
      [[ $actual == "$expected" ]] || die 'Enrollment changed; WebApp remains stopped for inspection.'
    elif pct exec "$ct" -- test -e "$reg"; then
      die 'Enrollment appeared; WebApp remains stopped for inspection.'
    fi
    for f in server.mjs node-client.mjs write-client.mjs; do
      pct push "$ct" "webapp/$f" "$dashboard/$f" --perms 0644
      pct exec "$ct" -- chown root:root "$dashboard/$f"
    done
    pct push "$ct" "$backup/new-nodes.json" "$cfg.paired-new" --perms 0640
    pct push "$ct" "$backup/node-trust.json" /etc/pveshare-web/node-trust.json --perms 0640
    pct exec "$ct" -- sh -ec 'chown root:pveshare-web "$1.paired-new" /etc/pveshare-web/node-trust.json; chmod 640 "$1.paired-new" /etc/pveshare-web/node-trust.json; mv -f -- "$1.paired-new" "$1"; rc-service pveshare-web start' sh "$cfg"
    echo 'Paired transport configured. The WebApp HTTP listener and Traefik URLs are unchanged.'
    ;;
  *) die 'Usage: paired-node-transport.sh prepare-node | activate-node | activate-web CTID PRIVATE_PAIR_FILE...';;
esac
