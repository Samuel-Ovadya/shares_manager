#!/usr/bin/env bash
# Native Proxmox bootstrap. No SSH, host package installs, or existing-guest changes.
set -Eeuo pipefail
export LC_ALL=C
tag=pveshare-web-bootstrap
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
pass() { printf 'PASS: %s\n' "$*"; }
usage() {
    cat <<'HELP'
Usage (as root on the chosen Proxmox node):
  bash install-webapp-lxc.sh           # interactive new CT creation + live checks
  bash install-webapp-lxc.sh --verify CTID  # read-only checks, running managed CT
  bash install-webapp-lxc.sh --resume CTID RAM # retry interrupted package bootstrap
Creates an unprivileged Alpine CT: 1 core, 256 MiB RAM and 2 GiB disk by default.
Optional RAM: 64/128/512 MiB; disk: 4 GiB. Package bootstrap uses at least 256 MiB.
Select storage, template and network explicitly; no app listener or HA yet.
HELP
}
[[ ${1:-} != --help && ${1:-} != -h ]] || { usage; exit 0; }
[[ $# == 0 || ( $# == 2 && $1 == --verify ) || ( $# == 3 && $1 == --resume ) ]] || { usage; exit 2; }
[[ $EUID == 0 ]] || die "Run locally as root on Proxmox."
for cmd in pct pvesm pvesh pveam python3 ip timeout; do command -v "$cmd" >/dev/null || die "Missing $cmd"; done
[[ -r /etc/pve/.vmlist ]] || die "Proxmox guest inventory unavailable."
valid_id() { [[ $1 =~ ^[1-9][0-9]{2,8}$ ]] && (( 10#$1 <= 999999999 )); }
valid_name() { [[ $1 =~ ^[[:alnum:]][[:alnum:]_.-]{0,63}$ ]]; }
verify_config() {
    local id=$1 conf
    valid_id "$id" || die "Invalid CTID"
    conf=$(pct config "$id")
    grep -qx "tags: $tag" <<<"$conf" || die "CT is not an installer-tagged container."
    grep -qx 'unprivileged: 1' <<<"$conf" || die "CT must be unprivileged."
    grep -qx 'ostype: alpine' <<<"$conf" || die "CT must be Alpine."
    grep -qx 'hostname: pveshare-web' <<<"$conf" || die "Unexpected hostname."
    grep -qx 'cores: 1' <<<"$conf" && grep -Eq '^memory: (64|128|256|512)$' <<<"$conf" &&
        grep -qx 'swap: 0' <<<"$conf" || die "Unexpected resource configuration."
    grep -Eq '^rootfs: .*,size=(2|4)G(,|$)' <<<"$conf" || die "Unexpected rootfs size."
    if grep -Eq '^(mp[0-9]+|dev[0-9]+|lxc\..*|features|hookscript):' <<<"$conf"; then
        die "Unexpected passthrough, custom LXC configuration or features."
    fi
    if grep -Eq '^onboot: 1$' <<<"$conf"; then die "Unexpected boot activation."; fi
    [[ $(pct status "$id") == 'status: running' ]] || die "CT must already be running."
    pass "Unprivileged Alpine CT, expected resources, no host bind mounts or extra features"
}
verify() {
    local id=$1
    verify_config "$id"
    pct exec "$id" -- /bin/sh -ec '
        awk "\$1 == 0 && \$2 != 0 {ok=1} END {exit !ok}" /proc/self/uid_map
        test -f /opt/pveshare-web/.bootstrap-v1
        test "$(stat -c "%u:%a" /opt/pveshare-web)" = 0:755
        test "$(stat -c "%u:%a" /opt/pveshare-web/.bootstrap-v1)" = 0:644
        test "$(stat -c "%u:%a" /etc/pveshare-web)" = 0:750
        test "$(stat -c "%g" /etc/pveshare-web)" = "$(id -g pveshare-web)"
        test "$(stat -c "%u:%a" /var/lib/pveshare-web)" = "$(id -u pveshare-web):700"
        apk info -e nodejs >/dev/null
        apk info -e ca-certificates >/dev/null
        if apk info | grep -Eq "^openssh(-server.*)?$|^dropbear(-.*)?$"; then exit 1; fi
        test -s /etc/ssl/certs/ca-certificates.crt
        test "$(id -u pveshare-web)" != 0
        su -s /bin/sh -c "node -e '\''if (!process.getuid() || +process.versions.node.split(\".\")[0] < 22) process.exit(1); console.log(\"Node.js\", process.version, \"uid\", process.getuid())'\''" pveshare-web
        su -s /bin/sh -c "test ! -w /opt/pveshare-web && test ! -w /etc/pveshare-web && test -w /var/lib/pveshare-web" pveshare-web
        printf "Alpine "; cat /etc/alpine-release
        apk info -v nodejs ca-certificates
    '
    pass "Signed distro runtime, CA bundle, non-root app identity and restricted directories; no SSH server package"
}

snapshot() {
    python3 - "$id" <<'PY'
from pathlib import Path
import hashlib, sys
for p in sorted(Path('/etc/pve/nodes').glob('*/*/*.conf')):
    if p.parent.name not in ('lxc', 'qemu-server') or p.stem == sys.argv[1]:
        continue
    print(p, hashlib.sha256(p.read_bytes()).hexdigest())
PY
}
wait_for_network() {
    local id=$1 attempt
    echo "Waiting for CT $id network (IPv4, default route, repository DNS)..."
    for ((attempt=1; attempt<=24; attempt++)); do
        if timeout 5s pct exec "$id" -- /bin/sh -ec '
            ip -4 addr show dev eth0 | grep -q "inet "
            ip -4 route show default | grep -q "^default "
            mirror=
            while IFS= read -r repo; do
                case "$repo" in
                    http://*|https://*) mirror=${repo#*://}; mirror=${mirror%%/*}; mirror=${mirror%%:*}; break ;;
                esac
            done < /etc/apk/repositories
            test -n "$mirror"
            nslookup "$mirror" >/dev/null 2>&1
        ' >/dev/null 2>&1; then
            pass "CT $id network ready"
            return 0
        fi
        printf 'Waiting for network (%s/24)...\n' "$attempt"
        (( attempt == 24 )) || sleep 5
    done
    die "CT $id network not ready; check DHCP, gateway and DNS inside the CT. Use --resume CTID RAM only if package bootstrap is incomplete."
}

finish_bootstrap() {
    local id=$1 ram=$2 bootstrap_ram=$3
    wait_for_network "$id"
pct exec "$id" -- /bin/sh -ec '
    # Stable distribution repositories only; apk verifies signed packages.
    awk '\''/^[[:space:]]*(#|$)/ {next} $0 !~ /^https?:\/\/[^[:space:]]+\/alpine\/v[0-9]+\.[0-9]+\/(main|community)\/?$/ {bad=1} {n++} END {exit (bad || !n)}'\'' /etc/apk/repositories
    apk upgrade --no-cache
    apk add --no-cache nodejs ca-certificates
    addgroup -S pveshare-web
    adduser -S -D -H -s /sbin/nologin -G pveshare-web pveshare-web
    mkdir /opt/pveshare-web /etc/pveshare-web /var/lib/pveshare-web
    chown root:root /opt/pveshare-web
    chmod 755 /opt/pveshare-web
    chown root:pveshare-web /etc/pveshare-web
    chmod 750 /etc/pveshare-web
    chown pveshare-web:pveshare-web /var/lib/pveshare-web
    chmod 700 /var/lib/pveshare-web
    touch /opt/pveshare-web/.bootstrap-v1
    chmod 644 /opt/pveshare-web/.bootstrap-v1
'
if (( bootstrap_ram != ram )); then
    pct shutdown "$id" --timeout 60
    [[ $(pct status "$id") == 'status: stopped' ]] || die "New CT did not stop cleanly"
    pct set "$id" --memory "$ram"
    pct start "$id"
    wait_for_network "$id"
fi
}

if [[ ${1:-} == --resume ]]; then
    id=$2
    ram=$3
    [[ -t 0 && $ram =~ ^(64|128|256|512)$ ]] || die "Interactive resume with valid RAM required."
    verify_config "$id"
    bootstrap_ram=$(pct config "$id" | awk '$1=="memory:" {print $2}')
    [[ $bootstrap_ram =~ ^(256|512)$ ]] && (( bootstrap_ram >= ram )) || die "Unexpected bootstrap RAM; refusing resume."
    pct exec "$id" -- /bin/sh -ec '
        for p in /opt/pveshare-web /etc/pveshare-web /var/lib/pveshare-web; do
            test ! -e "$p" && test ! -L "$p"
        done
        test -r /etc/passwd && test -r /etc/group
        ! grep -q "^pveshare-web:" /etc/passwd /etc/group
    ' || die "Existing application state; refusing package-bootstrap resume."
    read -rp "Type RESUME to finish only installer-tagged CT $id: " confirm
    [[ $confirm == RESUME ]] || die "Cancelled."
    before=$(snapshot)
    finish_bootstrap "$id" "$ram" "$bootstrap_ram"
    verify "$id"
    [[ $(snapshot) == "$before" ]] || die "Other guest configuration changed during bootstrap."
    pass "Resumed WebApp LXC bootstrap; CTID=$id"
    exit
fi

if [[ $# == 2 ]]; then verify "$2"; exit; fi
[[ -t 0 ]] || die "Interactive terminal required."
read -rp "New CTID (suggested $(pvesh get /cluster/nextid --output-format json | python3 -c 'import json,sys; print(json.load(sys.stdin))')): " id
valid_id "$id" || die "Invalid CTID"
python3 - "$id" <<'PY'
import json, sys
with open('/etc/pve/.vmlist') as f:
    ids = json.load(f)['ids']
if sys.argv[1] in ids:
    sys.exit('CTID is already in use; refusing to modify an existing guest.')
PY
printf '\nTemplate storage options:\n'
pvesm status --content vztmpl
read -rp "Template storage: " tmpl_storage
valid_name "$tmpl_storage" || die "Invalid storage name"
pvesm status --content vztmpl | awk -v s="$tmpl_storage" '$1==s && $3=="active" {ok=1} END {exit !ok}' || die "Template storage not active"
printf '\nRoot filesystem storage options:\n'
pvesm status --content rootdir
read -rp "Root filesystem storage: " root_storage
valid_name "$root_storage" || die "Invalid storage name"
pvesm status --content rootdir | awk -v s="$root_storage" '$1==s && $3=="active" {ok=1} END {exit !ok}' || die "Root storage not active"
printf '\nInstalled Alpine templates:\n'
pveam list "$tmpl_storage" | awk '$1 ~ /:vztmpl\/alpine-/ {print $1}'
printf '\nAvailable Alpine templates (official Proxmox catalog):\n'
pveam available --section system | awk '$2 ~ /^alpine-/ {print $2}'
read -rp "Exact Alpine template filename (choose a supported release with Node.js >=22): " template
[[ $template =~ ^alpine-[[:alnum:]_.-]+\.tar\.(xz|zst|gz)$ ]] || die "Invalid Alpine template filename"
volume="$tmpl_storage:vztmpl/$template"
download=0
if ! pveam list "$tmpl_storage" | awk -v t="$volume" '$1==t {ok=1} END {exit !ok}'; then
    pveam available --section system | awk -v t="$template" '$2==t {ok=1} END {exit !ok}' || die "Not in official template catalog"
    download=1
fi
printf '\nLinux bridges:\n'
ip -br link show type bridge
read -rp "Management bridge: " bridge
valid_name "$bridge" && [[ -d /sys/class/net/$bridge/bridge ]] || die "Select an existing Linux bridge"
read -rp "IPv4 CIDR (e.g. 192.168.1.50/24) or dhcp: " addr
net="name=eth0,bridge=$bridge,ip=$addr,firewall=1"
if [[ $addr != dhcp ]]; then
    read -rp "IPv4 default gateway: " gateway
    python3 - "$addr" "$gateway" <<'PY'
import ipaddress, sys
assert '/' in sys.argv[1], 'IPv4 CIDR required'
a=ipaddress.IPv4Interface(sys.argv[1])
g=ipaddress.IPv4Address(sys.argv[2])
assert g in a.network and g != a.ip, 'Gateway must be on-link and distinct'
PY
    net="$net,gw=$gateway"
fi
read -rp "Runtime RAM in MiB (64/128/256/512) [256]: " ram
ram=${ram:-256}
[[ $ram =~ ^(64|128|256|512)$ ]] || die "Unsupported RAM selection"
read -rp "Root filesystem GiB (2/4) [2]: " disk
disk=${disk:-2}
[[ $disk =~ ^(2|4)$ ]] || die "Unsupported disk selection"
bootstrap_ram=$ram
(( ram >= 256 )) || bootstrap_ram=256
printf '\nCreate CT %s (pveshare-web), %s, rootfs %s:%s, %s\n' "$id" "$template" "$root_storage" "$disk" "$net"
printf '1 core, %s MiB runtime RAM (%s MiB during bootstrap), 0 swap; no HA/onboot, SSH, mounts or guest startup hooks.\n' "$ram" "$bootstrap_ram"
printf 'Requires container Internet/DNS access for Alpine packages. No host DNS or DNSMasq changes.\n'
printf 'Choose an unused static address or existing DHCP, trusted template/storage, no parallel admin changes.\n'
read -rp "Type CREATE to create and start ONLY the new CT: " confirm
[[ $confirm == CREATE ]] || die "Cancelled before changes."

before=$(snapshot)
if (( download )); then pveam download "$tmpl_storage" "$template"; fi
# No reuse, clone, host network adjustment, or automatic deletion on failure.
trap 'printf "Bootstrap interrupted/failed. Inspect new CTID %s; nothing will be destroyed automatically.\n" "$id" >&2' ERR
# The parent deployment uses umask 077 for private configuration.
# pct creates host-side directories that unprivileged mapped root must traverse.
(
    umask 022
    pct create "$id" "$volume" --hostname pveshare-web --ostype alpine \
        --unprivileged 1 --cores 1 --memory "$bootstrap_ram" --swap 0 --rootfs "$root_storage:$disk" \
        --net0 "$net" --onboot 0 --tags "$tag"
)
pct start "$id"
finish_bootstrap "$id" "$ram" "$bootstrap_ram"
verify "$id"
[[ $(snapshot) == "$before" ]] || die "Other guest configuration changed during bootstrap; investigate (no automatic repair)."
pass "Existing guest configuration hashes unchanged"
printf 'PASS: WebApp LXC bootstrap; CTID=%s (left running, no web application deployed)\n' "$id"
