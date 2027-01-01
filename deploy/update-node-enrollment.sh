#!/usr/bin/env bash
# Opt-in node invitation management on an existing password-protected paired WebApp.
set -Eeuo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
[[ $EUID == 0 && $# -ge 1 && $# -le 3 && $1 =~ ^[1-9][0-9]{2,8}$ ]] || { echo 'Usage: bash deploy/update-node-enrollment.sh CTID [--flexible|CIDR[,CIDR...]] [HTTPS_MACHINE_ORIGIN]' >&2; exit 2; }
ct=$1; ranges=${2:-}; endpoint=${3:-}
sha256sum --quiet -c deploy/SHA256SUMS
check(){ timeout 15s pct "$@"; }
echo '[1/3] Verify existing WebApp and paired authentication'
conf=$(check config "$ct")
grep -qx 'tags: pveshare-web-bootstrap' <<<"$conf"
grep -qx 'hostname: pveshare-web' <<<"$conf"
grep -qx 'unprivileged: 1' <<<"$conf"
[[ $(check status "$ct") == 'status: running' ]]
dashboard=/opt/pveshare-web/dashboard
config=/etc/pveshare-web/node-enrollment.json
files=(server.mjs write-client.mjs guest-agents.mjs paired-registry.mjs public/index.html public/app.js public/style.css)
check exec "$ct" -- sh -ec '
  for d in /opt/pveshare-web/dashboard /opt/pveshare-web/dashboard/public /etc/pveshare-web; do
    test -d "$d" && test ! -L "$d" && test "$(stat -c %u "$d")" = 0
  done
  test "$(stat -c "%u:%a" /var/lib/pveshare-web)" = "$(id -u pveshare-web):700"
  test ! -L /var/lib/pveshare-web
  test ! -L /etc/pveshare-web/admin-auth.enabled && test "$(cat /etc/pveshare-web/admin-auth.enabled)" = 1
  test -f /var/lib/pveshare-web/admin-password.json && test ! -L /var/lib/pveshare-web/admin-password.json
  test -f /etc/pveshare-web/node-trust.json && test ! -L /etc/pveshare-web/node-trust.json
  for f in "$@"; do
    test ! -e "$f.new" && test ! -L "$f.new"
    if [ "$f" = /opt/pveshare-web/dashboard/paired-registry.mjs ] && [ ! -e "$f" ] && [ ! -L "$f" ]; then continue; fi
    test -f "$f" && test ! -L "$f" && test "$(stat -c %u "$f")" = 0
  done
' sh "${files[@]/#/$dashboard/}"
check exec "$ct" -- cat /etc/pveshare-web/nodes.json | python3 -I -c 'import json,sys; d=json.load(sys.stdin); sys.exit(0 if d.get("transport")=="paired-https" and d.get("enable_writes") is True and d.get("registration",{}).get("enabled") is not True else 1)'
tmp=$(mktemp -d /root/pveshare-node-enrollment.XXXXXX)
trap 'rm -rf -- "$tmp"' EXIT
echo '[2/3] Check enrollment configuration'
check exec "$ct" -- sh -ec 'test ! -L "$1" && test ! -e "$1.new" && test ! -L "$1.new"' sh "$config"
existing=no
if check exec "$ct" -- test -e "$config"; then
  existing=yes
  check exec "$ct" -- cat "$config" > "$tmp/previous.json"
  if [[ -z $endpoint ]]; then endpoint=$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["endpoint"])' "$tmp/previous.json"); fi
  if [[ -z $ranges ]]; then ranges=$(python3 -I -c 'import json,sys; print(",".join(json.load(open(sys.argv[1]))["allowed_cidrs"]) or "--flexible")' "$tmp/previous.json"); fi
else
  rc=$?; [[ $rc == 1 ]] || exit "$rc"
  check exec "$ct" -- sh -ec 'test ! -e /var/lib/pveshare-web/paired-registered-nodes.json && test ! -L /var/lib/pveshare-web/paired-registered-nodes.json'
fi
if [[ -z $ranges ]]; then ranges=--flexible; fi
if [[ -z $endpoint ]]; then
  endpoint=$(check exec "$ct" -- cat /etc/pveshare-web/guest-agent.json | python3 -I -c 'import json,sys; print(json.load(sys.stdin)["endpoint"])') || { echo 'Supply the HTTPS machine origin as argument 3; route it to CT port 8081.' >&2; exit 1; }
fi
python3 -I - "$ranges" "$endpoint" "$tmp/config.json" <<'PY'
import ipaddress,json,pathlib,sys,urllib.parse
ranges,endpoint,out=sys.argv[1:]
u=urllib.parse.urlsplit(endpoint)
if u.scheme!="https" or not u.hostname or u.username is not None or u.password is not None or endpoint!="https://"+u.netloc or u.netloc!=u.netloc.lower() or u.port==443 or any(c.isspace() for c in endpoint):
    raise SystemExit("Use an exact HTTPS machine origin without a path or default port.")
nets=[] if ranges=="--flexible" else [ipaddress.IPv4Network(x.strip(),strict=True) for x in ranges.split(",")]
private=[ipaddress.IPv4Network(n) for n in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")]
if len(nets)>8 or any(n.prefixlen<16 or not any(n.subnet_of(p) for p in private) for n in nets):
    raise SystemExit("Supply up to 8 private management CIDRs, /16 to /32, or --flexible.")
pathlib.Path(out).write_text(json.dumps({"schema_version":1,"endpoint":endpoint,"allowed_cidrs":[str(n) for n in nets]})+"\n")
PY
if [[ $existing == yes ]]; then
  python3 -I - "$tmp/config.json" "$tmp/previous.json" <<'PY'
import json,sys
new,old=[json.load(open(p)) for p in sys.argv[1:]]
if new["endpoint"]!=old["endpoint"]: raise SystemExit("Existing machine origin cannot be changed by this updater.")
if new!=old: print("Explicit enrollment network policy change:",old["allowed_cidrs"],"->",new["allowed_cidrs"])
PY
fi
if [[ $ranges == --flexible ]]; then echo 'Network policy: flexible (RFC1918 private IPv4 only).'; else echo "Network policy: strict ($ranges)."; fi
check exec "$ct" -- rc-service pveshare-web status
echo "Machine endpoint: $endpoint (HTTPS through Traefik to CT port 8081)."
echo 'Existing guest machine router may be reused. If absent, configure a dedicated HTTPS machine router; do not expose browser management on it.'
echo 'Pause browser management and in-flight operations. Only the CT WebApp service restarts.'
read -rp 'Type ENABLE: ' answer
[[ $answer == ENABLE ]] || exit 1
backup=$(mktemp -d /root/pveshare-node-enrollment-backup.XXXXXX)
mkdir -p "$backup/public"
echo "Recovery backup: $backup"
trap 'echo "Enrollment update interrupted; keep ingress paused and inspect $backup" >&2' ERR
echo '[3/3] Install WebApp payload'
pct exec "$ct" -- rc-service pveshare-web stop
# Validate any current saved dynamic addresses against the new policy after
# stopping the WebApp, so no concurrent enrollment can change the state.
registry=/var/lib/pveshare-web/paired-registered-nodes.json
if check exec "$ct" -- test -e "$registry"; then
  check exec "$ct" -- test ! -L "$registry" || { pct exec "$ct" -- rc-service pveshare-web start; exit 1; }
  check exec "$ct" -- cat "$registry" | python3 -I -c '
import ipaddress,json,sys
cfg=json.load(open(sys.argv[1])); state=json.load(sys.stdin)
nets=[ipaddress.IPv4Network(n) for n in cfg["allowed_cidrs"]]
private=[ipaddress.IPv4Network(n) for n in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")]
overrides={a["node"]:a["host"] for a in state.get("addresses",[])}
for host in [overrides.get(row["node"],row["host"]) for row in state["nodes"]]+list(overrides.values()):
    ip=ipaddress.IPv4Address(host)
    if not any(ip in n for n in private) or (nets and not any(ip in n for n in nets)):
        raise SystemExit("New policy excludes existing saved address; retain the previous policy.")
' "$tmp/config.json" || { pct exec "$ct" -- rc-service pveshare-web start; exit 1; }
else
  rc=$?; [[ $rc == 1 ]] || { pct exec "$ct" -- rc-service pveshare-web start; exit "$rc"; }
fi
if check exec "$ct" -- test -e "$registry"; then
  pct pull "$ct" "$registry" "$backup/paired-registered-nodes.json"
  chmod 600 "$backup/paired-registered-nodes.json"
else
  rc=$?; [[ $rc == 1 ]] || exit "$rc"
fi
for f in "${files[@]}"; do
  if pct exec "$ct" -- test -f "$dashboard/$f"; then pct pull "$ct" "$dashboard/$f" "$backup/$f"; fi
done
if [[ $existing == yes ]]; then pct pull "$ct" "$config" "$backup/node-enrollment.json"; fi
for f in "${files[@]}"; do
  pct push "$ct" "webapp/$f" "$dashboard/$f.new" --perms 0644
  pct exec "$ct" -- sh -ec 'chown root:root "$1.new"; chmod 644 "$1.new"; mv -f "$1.new" "$1"' sh "$dashboard/$f"
done
if [[ $existing == no ]] || ! cmp -s "$tmp/config.json" "$tmp/previous.json"; then
  pct push "$ct" "$tmp/config.json" "$config.new" --perms 0640
  pct exec "$ct" -- sh -ec 'chown root:pveshare-web "$1.new"; chmod 640 "$1.new"; mv -f "$1.new" "$1"' sh "$config"
fi
pct exec "$ct" -- rc-service pveshare-web start
echo 'Enrollment UI installed. Existing manually paired nodes remain paired. Reload the HTTPS WebApp.'
