#!/usr/bin/env bash
# ============================================================
# PVE DSM SMB3 Share Manager
# Root-managed CIFS mounts with per-share systemd services
# Backward-compatible interactive and CLI interface
# ============================================================

set -o pipefail
umask 077

CONFIG_DIR="/etc/share_manager/shares"
CREDENTIALS_DIR="/etc/share_manager/credentials"
ATTACHMENTS_DIR="/etc/pve/share-manager/attachments"
SYSTEMD_DIR="/etc/systemd/system"
LOCK_DIR="/run/lock/share-manager"
MOUNT_BASE="/mnt/nas"
SCRIPT_PATH="$(readlink -f "$0")"
JSON_MODE=0
MUTATION_META=""

# ------------------------------------------------------------
# Output and common helpers
# ------------------------------------------------------------

log() { printf '%s\n' "$*"; }
err() { printf 'ERROR: %s\n' "$*" >&2; }

# Optional machine-readable identity channel, separate from human diagnostics.
report_resource() {
    [[ -n $MUTATION_META ]] || return 0
    printf '%s\n%s\n' "$1" "$2" > "$MUTATION_META"
}

require_root() {
    if [[ "$EUID" -ne 0 ]]; then
        err "Run this script as root."
        return 1
    fi
}

initialize_directories() {
    install -d -o root -g root -m 700 /etc/share_manager || return 1
    install -d -o root -g root -m 700 "$CONFIG_DIR" "$CREDENTIALS_DIR" || return 1
    if [[ -e "$MOUNT_BASE" || -L "$MOUNT_BASE" ]]; then
        [[ -d "$MOUNT_BASE" && ! -L "$MOUNT_BASE" && $(stat -c %u "$MOUNT_BASE") == 0 ]] || return 1
    else
        [[ -d /mnt && ! -L /mnt && $(stat -c %u /mnt) == 0 ]] || return 1
        install -d -o root -g root -m 755 "$MOUNT_BASE" || return 1
    fi
    # /etc/pve is pmxcfs: create directories without chmod/chown.
    mkdir -p "$ATTACHMENTS_DIR" || return 1
    install -d -o root -g root -m 700 "$LOCK_DIR"
}

install_dependencies() {
    local missing=()
    command -v mount.cifs >/dev/null 2>&1 || missing+=(cifs-utils)
    command -v fuser >/dev/null 2>&1 || missing+=(psmisc)
    command -v python3 >/dev/null 2>&1 || missing+=(python3)

    if ((${#missing[@]})); then
        log "Installing dependencies: ${missing[*]}"
        if ! command -v apt-get >/dev/null 2>&1; then
            err "Missing dependencies (${missing[*]}) and apt-get is unavailable."
            return 1
        fi
        apt-get update && apt-get install -y "${missing[@]}" || {
            err "Dependency installation failed."
            return 1
        }
    fi
}

valid_share_name() {
    [[ "${1:-}" =~ ^[a-zA-Z0-9._-]+$ ]] && [[ "$1" != "." && "$1" != ".." ]]
}

validate_share_name() {
    if ! valid_share_name "${1:-}"; then
        err "Invalid share name. Use only letters, numbers, dot, underscore and hyphen."
        return 1
    fi
}

validate_host() {
    local host="${1:-}"
    [[ -n $host && $host != */* && $host != *[[:cntrl:][:space:]]* ]]
}

validate_mount_point() {
    local path="${1:-}"
    [[ $path == /* && $path != / && $path != *,* && $path != *[[:cntrl:]]* &&
       $path != *//* && $path != */ && "/$path/" != */../* && "/$path/" != */./* ]]
}

# SHARE_ID is a generated UUID, independent of DSM address and share name.
SHARE_ID=""
share_config_path() { printf '%s/%s.conf' "$CONFIG_DIR" "$1"; }
share_credentials_path() { printf '%s/%s' "$CREDENTIALS_DIR" "$1"; }
share_service_name() { printf 'share-manager@%s.service' "$1"; }

new_share_id() {
    if [[ -r /proc/sys/kernel/random/uuid ]]; then
        tr -d '\n-' < /proc/sys/kernel/random/uuid
    else
        cat /proc/sys/kernel/random/uuid | tr -d '\n-'
    fi
}

confirm() {
    local answer
    [[ -t 0 ]] || { err "Confirmation required but no interactive terminal is available. Use --yes only for the operation confirmation; process termination is never implied."; return 1; }
    read -r -p "$1 [y/N]: " answer
    [[ "$answer" =~ ^[Yy]$ ]]
}

prompt_value() {
    local prompt="$1" variable="$2" default="${3:-}" value
    if [[ ! -t 0 ]]; then
        err "Missing required value '$variable'; cannot prompt without a terminal."
        return 1
    fi
    if [[ -n "$default" ]]; then
        read -r -p "$prompt [$default]: " value
        value="${value:-$default}"
    else
        read -r -p "$prompt" value
    fi
    printf -v "$variable" '%s' "$value"
}

prompt_secret() {
    local variable="$1" value
    if [[ ! -t 0 ]]; then
        err "Missing password; use --password-stdin or run interactively."
        return 1
    fi
    read -r -s -p "Enter DSM password: " value
    printf '\n'
    printf -v "$variable" '%s' "$value"
}

# ------------------------------------------------------------
# Configuration and status
# ------------------------------------------------------------

# Parse the simple assignments emitted by printf %q without executing files.
# Unsupported quoting fails closed. Bash strings containing control bytes are invalid.
read_record() {
    local file=$1 kind=$2 line key raw value
    local -A seen=()
    [[ -f $file && ! -L $file ]] || return 1
    if [[ $kind == share ]]; then
        unset SHARE_ID SHARE_NAME DSM_IP MOUNT_POINT USERNAME FILE_MODE DIR_MODE
    else
        unset ATTACHMENT_ID TYPE VMID SHARE_NAME SHARE_ID SUBDIR GUEST_PATH HOST_PATH ATTACHED SLOT DIRID TAG GUEST_INSTANCE
    fi
    while IFS= read -r line || [[ -n $line ]]; do
        [[ -z $line || $line == \#* ]] && continue
        [[ $line == *=* ]] || return 1
        key=${line%%=*}
        raw=${line#*=}
        case "$kind:$key" in
            share:DSM_IP|share:MOUNT_POINT|share:USERNAME|share:SHARE_ID|share:SHARE_NAME|share:FILE_MODE|share:DIR_MODE|\
            attachment:ATTACHMENT_ID|attachment:TYPE|attachment:VMID|attachment:SHARE_NAME|\
            attachment:SHARE_ID|attachment:SUBDIR|attachment:GUEST_PATH|attachment:HOST_PATH|\
            attachment:ATTACHED|attachment:SLOT|attachment:DIRID|attachment:TAG|attachment:GUEST_INSTANCE) ;;
            *) return 1 ;;
        esac
        [[ ! ${seen[$key]+x} && $raw != *[[:cntrl:]]* && $raw != \$\'* ]] || return 1
        seen[$key]=1
        if [[ ${#raw} -ge 2 && ( $raw == \"*\" || $raw == \'*\' ) ]]; then
            value=${raw:1:${#raw}-2}
        else
            value=
            while [[ -n $raw ]]; do
                if [[ ${raw:0:1} == \\ ]]; then
                    raw=${raw:1}
                    [[ -n $raw ]] || return 1
                fi
                value+=${raw:0:1}
                raw=${raw:1}
            done
        fi
        printf -v "$key" '%s' "$value"
    done < "$file" || return 1
    if [[ $kind == share ]]; then
        local base=${file##*/}
        SHARE_ID=${SHARE_ID:-${base%.conf}}
        # Old records may omit both modes. Explicit invalid/empty values fail closed.
        FILE_MODE=${FILE_MODE-0666}
        DIR_MODE=${DIR_MODE-0777}
        [[ $FILE_MODE =~ ^0?[0-7]{3}$ && $DIR_MODE =~ ^0?[0-7]{3}$ ]] || return 1
        FILE_MODE="0${FILE_MODE: -3}"
        DIR_MODE="0${DIR_MODE: -3}"
        [[ $base == "$SHARE_ID.conf" && -n $USERNAME && $SHARE_ID != --* ]] &&
            valid_share_name "$SHARE_ID" && valid_share_name "$SHARE_NAME" &&
            validate_host "$DSM_IP" && validate_mount_point "$MOUNT_POINT"
    else
        valid_share_name "$SHARE_ID" && [[ $TYPE =~ ^(lxc|vm)$ && $VMID =~ ^[1-9][0-9]{0,8}$ ]]
    fi
}

load_share_config() {
    local requested="$1" config_file candidate matches=0 exact_matches=0 matched_file="" exact_file="" candidate_id
    SHARE_ID=""
    # Prefer an exact ID match over a display-name match. This lets a legacy
    # share whose ID is its old name remain selectable after a duplicate name
    # is added with a generated UUID.
    shopt -s nullglob
    for candidate in "$CONFIG_DIR"/*.conf; do
        [[ -f "$candidate" && ! -L "$candidate" ]] || continue
        unset SHARE_ID SHARE_NAME DSM_IP MOUNT_POINT USERNAME
        read_record "$candidate" share || continue
        candidate_id="${SHARE_ID:-$(basename "$candidate" .conf)}"
        if [[ "$candidate_id" == "$requested" ]]; then
            ((exact_matches+=1))
            exact_file="$candidate"
        elif [[ "${SHARE_NAME:-}" == "$requested" ]]; then
            ((matches+=1))
            matched_file="$candidate"
        fi
    done
    shopt -u nullglob
    if ((exact_matches == 1)); then
        config_file="$exact_file"
    elif ((exact_matches > 1)); then
        err "Share ID '$requested' is not unique; inspect the share configuration directory."
        return 1
    elif ((matches == 1)); then
        config_file="$matched_file"
    elif ((matches > 1)); then
        err "Share name '$requested' is ambiguous. Use the UUID shown by 'list'."
        return 1
    else
        err "Share '$requested' is not configured."
        return 1
    fi

    read_record "$config_file" share || return 1
    SHARE_ID="${SHARE_ID:-$(basename "$config_file" .conf)}" # Legacy configs use their old filename as ID.
    if [[ -z "${SHARE_NAME:-}" || -z "${DSM_IP:-}" || -z "${USERNAME:-}" ]] || ! validate_host "${DSM_IP:-}" || ! validate_mount_point "${MOUNT_POINT:-}"; then
        err "Invalid configuration for '$requested'."
        return 1
    fi
}

list_shares_text() {
    log "Configured shares:"
    local cfg found=0 id
    shopt -s nullglob
    for cfg in "$CONFIG_DIR"/*.conf; do
        found=1
        unset SHARE_ID SHARE_NAME DSM_IP MOUNT_POINT USERNAME
        read_record "$cfg" share || { err "Invalid share record $cfg"; return 1; }
        id="${SHARE_ID:-$(basename "$cfg" .conf)}"
        printf '%s | id=%s | dsm=%s | mount=%s\n' "${SHARE_NAME:-unknown}" "$id" "${DSM_IP:-unknown}" "${MOUNT_POINT:-unknown}"
    done
    shopt -u nullglob
    ((found)) || log "No configured shares."
}

verify_share_mount() {
    local expected_source actual_type actual_source
    expected_source="//${DSM_IP}/${SHARE_NAME}"

    mountpoint -q "$MOUNT_POINT" || return 1
    command -v findmnt >/dev/null 2>&1 || {
        err "findmnt is required to verify mounted share identity."
        return 1
    }

    actual_type="$(findmnt -rn -M "$MOUNT_POINT" -o FSTYPE 2>/dev/null)" || return 1
    actual_source="$(findmnt -rn -M "$MOUNT_POINT" -o SOURCE 2>/dev/null)" || return 1
    if [[ "$actual_type" != "cifs" || "$actual_source" != "$expected_source" ]]; then
        err "Mount point '$MOUNT_POINT' is occupied by '$actual_type:$actual_source', not '$expected_source'."
        return 1
    fi
    return 0
}

# Pass only public fields, using NUL separators so paths survive intact.
inventory_records() (
    shopt -s nullglob
    local cfg
    if [[ -e $CONFIG_DIR && ( ! -d $CONFIG_DIR || ! -r $CONFIG_DIR ) ]]; then
        printf '%s\0' E "Share directory unavailable"
    fi
    for cfg in "$CONFIG_DIR"/*.conf; do
        if read_record "$cfg" share; then
            printf '%s\0' S "$SHARE_ID" "$SHARE_NAME" "$DSM_IP" "$MOUNT_POINT"
        else
            printf '%s\0' E "Invalid share: ${cfg##*/}"
        fi
    done
    [[ $1 != list ]] || return 0
    if [[ ! -d $ATTACHMENTS_DIR || ! -r $ATTACHMENTS_DIR ]]; then
        printf '%s\0' E "Attachment directory unavailable"
    fi
    for cfg in "$ATTACHMENTS_DIR"/*.conf; do
        local record_id=${cfg##*/}
        if load_attachment "${record_id%.conf}" 2>/dev/null; then
            printf '%s\0' A "$ATTACHMENT_ID" "$TYPE" "$VMID" "$SHARE_ID" "$SUBDIR" "$GUEST_PATH" "$SLOT" "$DIRID" "$ATTACHED" "${GUEST_INSTANCE:-}"
        else
            printf '%s\0' E "Invalid or legacy attachment: ${cfg##*/}"
        fi
    done
)

live_inventory() {
    inventory_records "$1" | python3 /dev/fd/3 "$1" "${2:-0}" "$(get_local_pve_node)" "${3:-0}" "${SCRIPT_PATH%/*}" 3<<'PY'
import datetime, functools, json, os, posixpath, re, socket, subprocess, sys

mode, connectivity, node, vm_probe, module_path = sys.argv[1:]
sys.path.insert(0,module_path)
import guest_identity as gi
errors=[]
shares={}
attachments=[]
owners={}
if mode != "list":
    try:
        with open("/etc/pve/.vmlist", encoding="utf-8") as stream:
            owners=json.load(stream)["ids"]
        if not isinstance(owners,dict): raise ValueError()
    except (OSError,ValueError,TypeError,KeyError):
        errors.append("Cluster guest ownership unavailable")
        owners={}

@functools.lru_cache(None)
def probe(*args):
    try:
        p=subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, timeout=4, text=True, errors="replace")
        if p.returncode == 0 or (args[0]=="systemctl" and p.stdout.strip() in
                ("disabled","masked","inactive","failed","static","masked-runtime","not-found","activating","deactivating","reloading")):
            return p.stdout.strip()
    except (OSError,subprocess.TimeoutExpired):
        pass
    errors.append("Probe unavailable: "+" ".join(args))
    return None

def service(unit):
    enabled=probe("systemctl","is-enabled",unit)
    active=probe("systemctl","is-active",unit)
    return dict(service_enabled=True if enabled=="enabled" else
                False if enabled in ("masked","static","disabled","masked-runtime","not-found") else None,
                unit_file_state=enabled, service_active=active)

def mounts(text):
    if text is None:
        return None
    def decode(field):
        return re.sub(r"\\([0-7]{3})",lambda m: chr(int(m[1],8)),field)
    result={}
    try:
        for line in text.splitlines():
            left,right=line.split(" - ",1)
            fields=left.split()
            fs,src=right.split()[:2]
            result.setdefault(decode(fields[4]),[]).append((fs,decode(src),decode(fields[3])))
        return result or None
    except (ValueError,IndexError):
        return None

try:
    with open("/proc/self/mountinfo",errors="replace") as stream:
        host=mounts(stream.read())
except OSError:
    host=None
if host is None:
    errors.append("Host mount table unavailable")

@functools.lru_cache(None)
def reachable(server):
    if connectivity!="1": return None
    try:
        with socket.create_connection((server,445),timeout=1): return True
    except OSError: return False

def inspect(table,path,identity):
    if table is None or identity is None: return "unknown"
    if path not in table: return "absent"
    return "matching" if table[path]==[identity] else "conflict"

@functools.lru_cache(None)
def guest_config(ct,vmid):
    # Read only the local guest's current config; ignore snapshot/pending sections.
    # Unexpected syntax or unavailable files fall back to the existing PVE CLI.
    try:
        directory="lxc" if ct else "qemu-server"
        with open("/etc/pve/local/"+directory+"/"+vmid+".conf",encoding="utf-8") as stream:
            lines=[]
            keys=set()
            for line in stream:
                line=line.strip()
                if not line or line.startswith("#"): continue
                if re.fullmatch(r"\[[^\]]+\]",line): break
                match=re.fullmatch(r"([\w-]+):\s*(.*)",line)
                if not match or match[1] in keys: raise ValueError()
                keys.add(match[1])
                lines.append(line)
            if not lines: raise ValueError()
        return "\n".join(lines)
    except (OSError,UnicodeError,ValueError):
        return probe("pct" if ct else "qm","config",vmid,"--current","1")

def decode_mapping_row(row):
    if isinstance(row,str):
        fields={}
        for part in row.split(","):
            key,value=part.split("=",1)
            if key in fields: raise ValueError()
            fields[key]=value
        row=fields
    if not isinstance(row,dict) or not isinstance(row.get("node"),str) or not isinstance(row.get("path"),str):
        raise ValueError()
    return row

@functools.lru_cache(None)
def directory_mappings():
    try:
        result={}
        tag=None
        with open("/etc/pve/mapping/directory.cfg",encoding="utf-8") as stream:
            for line in stream:
                if not line.strip() or line.lstrip().startswith("#"): continue
                if not line[0].isspace():
                    tag=line.strip()
                    if not re.fullmatch(r"[A-Za-z0-9_.-]+",tag) or tag in result: raise ValueError()
                    result[tag]=[]
                else:
                    if tag is None: raise ValueError()
                    key,value=line.strip().split(None,1)
                    if key=="map": result[tag].append(decode_mapping_row(value))
                    elif key!="description": raise ValueError()
        if any(not rows for rows in result.values()): raise ValueError()
        return result
    except (OSError,UnicodeError,ValueError,TypeError):
        pass
    # A single complete API inventory for all attachments on this node.
    raw=probe("pvesh","get","/cluster/mapping/dir","--output-format","json")
    if raw is None: return None
    try:
        result={}
        data=json.loads(raw)
        if not isinstance(data,list): raise ValueError()
        for item in data:
            tag=item["id"]
            if tag in result or not isinstance(item["map"],list): raise ValueError()
            result[tag]=[decode_mapping_row(row) for row in item["map"]]
        return result
    except (KeyError,TypeError,ValueError):
        errors.append("Unreadable directory mappings")
        return None

def mapping(tag,path):
    rows=directory_mappings()
    if rows is None: return None
    return [r["path"] for r in rows.get(tag,[]) if r["node"]==node]==[path]

@functools.lru_cache(None)
def vm_mount_table(vmid):
    raw=probe("qm","guest","exec",vmid,"--timeout","3","--","/bin/cat","/proc/self/mountinfo")
    try:
        reply=json.loads(raw)
        if (reply.get("exitcode")!=0 or reply.get("out-truncated") or
                not isinstance(reply.get("out-data"),str)):
            raise ValueError()
        return mounts(reply["out-data"])
    except (AttributeError,TypeError,ValueError):
        return None

def guest(a):
    ct=a["type"]=="lxc"
    vmid=a["vmid"]
    share=shares.get(a["share_id"])
    path=posixpath.normpath(posixpath.join(share["mount_point"],a["subdir"])) if share else None
    tag=a["dirid"] or "sm"+a["id"][:12]
    a.update(configured=None, pending=None, runtime="unknown", observed_slot=None, mapping_matches=None,
             observed_guest_paths=None, slot_conflict=None, attached=None,
             service_enabled=None, unit_file_state=None, service_active=None)
    owner=owners.get(vmid)
    valid=isinstance(owner,dict) and owner.get("type")==("lxc" if ct else "qemu") and isinstance(owner.get("node"),str) and bool(owner["node"])
    # Never inspect a newly reused VMID, including via native guest exec.
    if valid and (not a.get("guest_instance") or gi.lookup(owner["node"],a["type"],vmid)!=a["guest_instance"]):
        a["owner_node"]=None
        a["ownership"]="unknown"
        a["runtime_reason"]="Guest instance unverified"
        return
    a["owner_node"]=owner["node"] if valid else None
    a["ownership"]="local" if valid and owner["node"]==node else "remote" if valid else "unknown"
    if a["ownership"]!="local":
        a["runtime_reason"]="Guest is owned by another node" if valid else "Guest ownership is unavailable"
        if not valid: errors.append("Guest ownership unavailable: "+vmid)
        return
    cfg=guest_config(ct,vmid)
    prefix="mp" if ct else "virtiofs"
    if cfg is not None and path:
        matches=[]
        conflict=False
        for index,value in re.findall("^"+prefix+r"(\d+):\s*([^\n]+)",cfg,re.M):
            parts=value.split(",")
            if ct:
                exact=parts[0].removeprefix("volume=")==path and "mp="+a["guest_path"] in parts
            else:
                exact=parts[0].removeprefix("dirid=")==tag
            if exact: matches.append(index)
            elif index==a["recorded_slot"] or (ct and "mp="+a["guest_path"] in parts):
                conflict=True
        a["pending"]=False
        if not ct and not matches and not conflict and a["recorded_attached"]:
            merged=probe("qm","config",vmid)
            if merged is None:
                a["pending"]=None
                return
            pending_matches=[index for index,value in re.findall(r"^virtiofs(\d+):\s*([^\n]+)",merged,re.M)
                             if value.split(",")[0].removeprefix("dirid=")==tag]
            if pending_matches==[a["recorded_slot"]]:
                matches=pending_matches
                a["pending"]=True
            elif pending_matches:
                conflict=True
        a["configured"]=len(matches)==1
        if len(matches)==1:
            a["observed_slot"]=matches[0]
            if not ct: a["mapping_matches"]=mapping(tag,path)
        a["slot_conflict"]=conflict or len(matches)>1
    if ct and share and a["guest_path"]:
        status=probe("pct","status",vmid)
        if status=="status: stopped":
            a["runtime"]="absent"
            a["observed_guest_paths"]=[]
        elif status=="status: running":
            table=mounts(probe("pct","exec",vmid,"--","cat","/proc/self/mountinfo"))
            identity=("cifs","//"+share["dsm_ip"]+"/"+share["name"],posixpath.normpath("/"+a["subdir"]))
            a["runtime"]=inspect(table,a["guest_path"],identity)
            if table is not None: a["observed_guest_paths"]=[a["guest_path"]] if a["runtime"]=="matching" else []
    elif not ct and vm_probe=="1":
        table=vm_mount_table(vmid)
        if table is None:
            a["runtime_reason"]="Guest agent returned no usable mount table"
        else:
            identity=("virtiofs",tag,"/")
            paths=sorted(path for path,entries in table.items() if
                         any(fs=="virtiofs" and src==tag for fs,src,_ in entries))
            a["observed_guest_paths"]=paths
            if a["guest_path"]:
                a["runtime"]=inspect(table,a["guest_path"],identity)
            elif not paths:
                a["runtime"]="absent"
            else:
                a["runtime"]="matching" if all(inspect(table,p,identity)=="matching" for p in paths) else "conflict"
    elif not ct:
        a["runtime_reason"]="Use --probe-vms with a trusted guest agent"
    a["attached"]=a["configured"]
    if not ct and a["configured"]: a["attached"]=a["mapping_matches"]
    a.update(service("share-attachment@"+a["id"]+".service"))

fields=iter(sys.stdin.buffer.read().decode(errors="replace").split("\0"))
for kind in fields:
    if kind=="E": errors.append(next(fields))
    if kind=="S":
        sid,name,server,path=[next(fields) for _ in range(4)]
        state=inspect(host,path,("cifs","//"+server+"/"+name,"/"))
        shares[sid]=dict(id=sid,name=name,dsm_ip=server,mount_point=path,mount_state=state,
                         mounted=None if state=="unknown" else state=="matching",
                         nas_reachable=reachable(server),**service("share-manager@"+sid+".service"))
    if kind=="A":
        row=dict(zip(("id","type","vmid","share_id","subdir","guest_path","recorded_slot","dirid","recorded_attached","guest_instance"),
                     [next(fields) for _ in range(10)]))
        row["guest_instance"]=row["guest_instance"] or None
        row["recorded_attached"]=row["recorded_attached"]=="1"
        guest(row)
        attachments.append(row)
out=dict(schema_version=1,node=node,observed_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),errors=errors)
if mode!="attachments": out["shares"]=list(shares.values())
if mode!="list": out["attachments"]=attachments
print(json.dumps(out,separators=(",",":")))
PY
}

# ------------------------------------------------------------
# Mount and unmount
# ------------------------------------------------------------

mount_preflight_modes() {
    python3 -I -B - "$SCRIPT_PATH" "$SHARE_ID" "$SHARE_NAME" "$DSM_IP" "$MOUNT_POINT" "$FILE_MODE" "$DIR_MODE" <<'PYMODE'
import sys
from pathlib import Path
sys.path.insert(0,str(Path(sys.argv[1]).parent))
import config_manager as cm
import share_apply
try:
    sid,name,server,path,f,d=sys.argv[2:]
    point=share_apply.empty_mount_path(path)
    f,d=cm.mount_modes(sid,name,server,path,f,d)
    point.mkdir(mode=0o755,exist_ok=True)
    print(f,d)
except (OSError,ValueError):
    raise SystemExit("Unsafe mount location or unverified permission definition")
PYMODE

}

mount_share_core() (
    local lock_fd
    acquire_attachment_lock lock_fd || return 1
    local name="$1" cred_file
    install_dependencies || return 1
    load_share_config "$name" || return 1
    report_resource share "$SHARE_ID" || return 1
    cred_file="$(share_credentials_path "$SHARE_ID")"
    if [[ ! -f "$cred_file" || -L "$cred_file" ]]; then
        [[ -z $MUTATION_META ]] || printf "%s\n" "credential-missing" >> "$MUTATION_META"
        err "Credentials missing for '$name'."
        return 1
    fi
    [[ "$MOUNT_POINT" == "$MOUNT_BASE"/* ]] && validate_mount_point "$MOUNT_POINT" || { err "Host mount must be under /mnt/nas."; return 1; }
    local mount_rc=0
    if [[ -e "$MOUNT_POINT" || -L "$MOUNT_POINT" ]]; then mountpoint -q "$MOUNT_POINT" || mount_rc=$?; else mount_rc=32; fi
    ((mount_rc == 0 || mount_rc == 32)) || { err "Mount inspection failed."; return 1; }
    if ((mount_rc == 0)); then
        verify_share_mount || return 1
        log "Already mounted and verified: $MOUNT_POINT"
        return 0
    fi
    local modes
    modes="$(mount_preflight_modes)" || return 1
    read -r FILE_MODE DIR_MODE <<< "$modes"
    [[ $FILE_MODE =~ ^0[0-7]{3}$ && $DIR_MODE =~ ^0[0-7]{3}$ ]] || return 1
    log "[mount] //$DSM_IP/$SHARE_NAME -> $MOUNT_POINT"
    # Shared RW presentation for all attached guest UIDs; NAS authorization
    # still uses the provisioned SMB credential. Never chmod NAS contents.
    local mount_diagnostic mount_failure=mount-failed
    if mount_diagnostic="$(LC_ALL=C mount -t cifs "//$DSM_IP/$SHARE_NAME" "$MOUNT_POINT" -o "credentials=$cred_file,uid=0,gid=0,file_mode=$FILE_MODE,dir_mode=$DIR_MODE,nosuid,nodev,iocharset=utf8,vers=3.0" 2>&1)"; then
        verify_share_mount || {
            err "Mount command succeeded, but the mounted filesystem identity could not be verified."
            return 1
        }
        log "Share '$name' mounted successfully."
        return 0
    fi
    # Only an explicit CIFS permission-denied diagnostic is access-denied.
    # It can mean invalid credentials OR a NAS share permission issue.
    # Never forward arbitrary helper output into the queue or UI.
    if grep -Eq '^mount error\(13\): Permission denied[[:space:]]*$' <<< "$mount_diagnostic"; then
        mount_failure=access-denied
        err "SMB access denied; check credentials and NAS share permissions."
    fi
    [[ -z $MUTATION_META ]] || printf '%s\n' "$mount_failure" >> "$MUTATION_META"
    err "Failed to mount '$name'."
    return 1
)

get_mount_pids() {
    fuser -m "$1" 2>/dev/null | tr ' ' '\n' | grep -E '^[0-9]+$' | sort -u || true
}

show_mount_processes() {
    local pid
    log "Processes using the mount:"
    for pid in "$@"; do
        ps -p "$pid" -o pid=,ppid=,user=,comm=,args= 2>/dev/null || true
    done
}

terminate_mount_users_interactive() {
    local -a pids=("$@") alive=() remaining=()
    local pid
    [[ -t 0 ]] || { err "Refusing to terminate mount users without an interactive terminal."; return 1; }
    for pid in "${pids[@]}"; do kill -0 "$pid" 2>/dev/null && alive+=("$pid"); done
    ((${#alive[@]})) || return 0
    show_mount_processes "${alive[@]}"
    log "WARNING: terminating these processes may affect other users or containers."
    confirm "Send SIGTERM to these processes?" || return 1
    kill -TERM "${alive[@]}" 2>/dev/null || true
    sleep 2
    for pid in "${alive[@]}"; do kill -0 "$pid" 2>/dev/null && remaining+=("$pid"); done
    ((${#remaining[@]})) || return 0
    show_mount_processes "${remaining[@]}"
    if confirm "Some processes remain. Send SIGKILL to them?"; then
        kill -KILL "${remaining[@]}" 2>/dev/null || true
        sleep 1
    else
        return 1
    fi
}

confirm_unmounted() {
    local rc=0
    mountpoint -q "$MOUNT_POINT" || rc=$?
    ((rc == 32)) || { err "Could not verify unmount."; return 1; }
}

unmount_share_core() (
    local lock_fd
    acquire_attachment_lock lock_fd || return 1
    local name="$1" allow_lazy="${2:-0}"
    local -a pids=()
    load_share_config "$name" || return 1
    report_resource share "$SHARE_ID" || return 1
    local rc=0
    mountpoint -q "$MOUNT_POINT" || rc=$?
    if ((rc != 0)); then
        ((rc == 32)) || { err "Mount inspection failed."; return 1; }
        log "Share '$name' is not mounted."
        return 0
    fi
    verify_share_mount || {
        err "Refusing to unmount '$MOUNT_POINT': it is not the configured SMB share."
        return 1
    }
    log "Attempting normal unmount: $MOUNT_POINT"
    if umount "$MOUNT_POINT"; then
        confirm_unmounted || return 1
        log "Normal unmount succeeded."
        return 0
    fi

    mapfile -t pids < <(get_mount_pids "$MOUNT_POINT")
    if ((${#pids[@]})); then
        if [[ -t 0 ]] && terminate_mount_users_interactive "${pids[@]}"; then
            if umount "$MOUNT_POINT"; then
                    confirm_unmounted || return 1
                log "Unmount succeeded after process cleanup."
                return 0
            fi
        else
            err "Mount is busy. No processes were terminated."
        fi
    fi

    if [[ "$allow_lazy" == "1" ]]; then
        log "Attempting explicitly requested lazy unmount..."
        if umount -l "$MOUNT_POINT"; then
            confirm_unmounted || return 1
            log "Lazy unmount requested."
            return 0
        fi
    fi
    err "Unmount failed; mount remains configured and no forced unmount was attempted."
    return 1
)

mount_all_shares() {
    local cfg name failed=0 found=0
    local MUTATION_META=""
    shopt -s nullglob
    for cfg in "$CONFIG_DIR"/*.conf; do
        [[ -f "$cfg" ]] || continue
        found=1
        name="$(basename "$cfg" .conf)"
        log "---- Mounting $name ----"
        mount_share_core "$name" || failed=1
    done
    shopt -u nullglob
    ((found)) || log "No configured shares."
    return "$failed"
}

# ------------------------------------------------------------
# systemd integration
# ------------------------------------------------------------

create_systemd_service() {
    local name="$1" service_file tmp_service
    load_share_config "$name" || return 1
    service_file="$SYSTEMD_DIR/$(share_service_name "$SHARE_ID")"
    tmp_service="$(mktemp "$SYSTEMD_DIR/.share-manager.XXXXXX")" || return 1

    if ! cat > "$tmp_service" <<UNIT
[Unit]
Description=Mount DSM SMB share: $SHARE_NAME ($SHARE_ID)
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
ExecStart=$SCRIPT_PATH mount $SHARE_ID
ExecStop=$SCRIPT_PATH unmount $SHARE_ID
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
UNIT
    then
        rm -f "$tmp_service"
        return 1
    fi

    chmod 644 "$tmp_service" && mv -f "$tmp_service" "$service_file" || {
        rm -f "$tmp_service"
        return 1
    }
    systemctl daemon-reload || return 1
}

enable_systemd_service() {
    local name="$1" service
    service="$(share_service_name "$name")"
    systemctl enable "$service" || return 1
    systemctl start "$service" || return 1
    load_share_config "$name" && verify_share_mount
}

disable_unit_policy() {
    local unit="$1" state
    state="$(systemctl is-enabled "$unit" 2>/dev/null)" || :
    case "$state" in
        enabled|enabled-runtime|linked|linked-runtime) systemctl disable "$unit" ;;
        disabled|static|masked|masked-runtime) return 0 ;;
        not-found) [[ ! -e "$SYSTEMD_DIR/$unit" ]] ;;
        *)
            if [[ ! -e "$SYSTEMD_DIR/$unit" && $(systemctl show "$unit" -p LoadState --value 2>/dev/null) == not-found ]]; then
                return 0
            fi
            err "Could not establish startup policy for $unit."; return 1 ;;

    esac
}

disable_systemd_service() {
    local name="$1" service
    service="$(share_service_name "$name")"
    # Stop first so an unmount failure is visible and does not get hidden
    # by systemctl's combined disable --now operation.
    local unit_rc=0
    systemctl is-active --quiet "$service" || unit_rc=$?
    case "$unit_rc" in
        0) systemctl stop "$service" || return 1 ;;
        3|4) ;;
        *) err "Could not establish activity of $service."; return 1 ;;
    esac
    disable_unit_policy "$service" || return 1
    return 0
}

# ------------------------------------------------------------
# Add and remove
# ------------------------------------------------------------

add_share() (
    local registration_fd
    exec {registration_fd}>"$LOCK_DIR/registration.lock" || return 1
    flock -w 30 -x "$registration_fd" || { err "Registration busy."; return 1; }
    local dsm_ip="" name="" mount_point="" username="" password="" overwrite=0 password_stdin=0 requested_id=""
    local do_mount=0 do_enable=0 do_unmount=0 do_disable=0
    local file_mode="" dir_mode=""
    local config_file cred_file tmp_config tmp_cred backup_config="" backup_cred="" old_mount_point="" definition_requested=0 existing=0 share_id="" cfg candidate_name candidate_host candidate_id

    while (($#)); do
        case "$1" in
            --id) (($# >= 2)) && [[ $2 =~ ^[a-f0-9]{32}$ && -z $requested_id ]] || { err "--id requires one lowercase 32-hex share ID."; return 2; }; requested_id="$2"; definition_requested=1; shift 2 ;;
            --dsm-ip) (($# >= 2)) || { err "--dsm-ip requires a value."; return 2; }; dsm_ip="$2"; definition_requested=1; shift 2 ;;
            --share|--name) (($# >= 2)) || { err "$1 requires a value."; return 2; }; name="$2"; shift 2 ;;
            --mount-point) (($# >= 2)) || { err "--mount-point requires a value."; return 2; }; mount_point="$2"; definition_requested=1; shift 2 ;;
            --file-mode) (($# >= 2)) && [[ $2 =~ ^0?[0-7]{3}$ && -z $file_mode ]] || { err "--file-mode requires one octal permission mode (e.g. 0766)."; return 2; }; file_mode="0${2: -3}"; definition_requested=1; shift 2 ;;
            --dir-mode) (($# >= 2)) && [[ $2 =~ ^0?[0-7]{3}$ && -z $dir_mode ]] || { err "--dir-mode requires one octal permission mode (e.g. 0777)."; return 2; }; dir_mode="0${2: -3}"; definition_requested=1; shift 2 ;;
            --username) (($# >= 2)) || { err "--username requires a value."; return 2; }; username="$2"; definition_requested=1; shift 2 ;;
            --password-stdin) password_stdin=1; definition_requested=1; shift ;;
            --overwrite) overwrite=1; definition_requested=1; shift ;;
            --mount) do_mount=1; shift ;;
            --enable) do_enable=1; shift ;;
            --unmount) do_unmount=1; shift ;;
            --disable) do_disable=1; shift ;;
            *) err "Unknown shares option: $1"; return 2 ;;
        esac
    done

    if [[ -n $requested_id && ( -z $name || -z $dsm_ip || -z $username || $password_stdin != 1 ) ]]; then
        err "--id requires --name, --dsm-ip, --username and --password-stdin."
        return 2
    fi
    [[ -n "$name" ]] || prompt_value "Enter share name or UUID: " name || return 2
    name="$(printf '%s' "$name" | xargs)"
    validate_share_name "$name" || return 2
    if ((definition_requested)) && [[ -z "$dsm_ip" ]]; then
        prompt_value "Enter DSM IP or hostname: " dsm_ip || return 2
        validate_host "$dsm_ip" || { err "Invalid DSM hostname or IP."; return 2; }
    fi
    # Existing shares can be selected by UUID (or legacy ID). For new or
    # overwritten definitions, identify the entry by SMB name plus DSM endpoint.
    local exact_count=0 name_count=0 exact_file="" name_file=""
    shopt -s nullglob
    for cfg in "$CONFIG_DIR"/*.conf; do
        [[ -f "$cfg" && ! -L "$cfg" ]] || continue
        unset SHARE_ID SHARE_NAME DSM_IP MOUNT_POINT USERNAME
        read_record "$cfg" share || { err "Invalid share record $cfg"; return 1; }
        candidate_name="${SHARE_NAME:-}"
        candidate_host="${DSM_IP:-}"
        candidate_id="${SHARE_ID:-$(basename "$cfg" .conf)}"
        if [[ "$candidate_id" == "${requested_id:-$name}" ]]; then
            ((exact_count+=1))
            exact_file="$cfg"
        fi
        if [[ "$candidate_name" == "$name" && ( "$definition_requested" == "0" || "$candidate_host" == "$dsm_ip" ) ]]; then
            ((name_count+=1))
            name_file="$cfg"
        fi
    done
    shopt -u nullglob

    if ((exact_count == 1)); then
        config_file="$exact_file"
    elif ((exact_count > 1)); then
        err "Share ID '$name' is not unique; inspect the share configuration directory."
        return 2
    elif ((name_count == 1)); then
        config_file="$name_file"
    elif ((name_count > 1)); then
        err "Share name '$name' is ambiguous. Use the UUID shown by 'list'."
        return 2
    fi
    if [[ -n $requested_id && -n $config_file ]]; then
        read_record "$config_file" share || return 1
        if [[ $SHARE_ID != "$requested_id" || $SHARE_NAME != "$name" || $DSM_IP != "$dsm_ip" ]]; then
            err "Requested ID or SMB endpoint conflicts with an existing registration."
            return 1
        fi
    fi
    if [[ -n "$config_file" ]]; then
        existing=1
        # Resolve the selected config's stored ID (legacy configs use filename).
        unset SHARE_ID SHARE_NAME DSM_IP MOUNT_POINT USERNAME
        read_record "$config_file" share || return 1
        share_id="${SHARE_ID:-$(basename "$config_file" .conf)}"
        old_mount_point="${MOUNT_POINT:-}"
        name="$SHARE_NAME"
        # Capture the selected record before other reads overwrite shell globals.
        file_mode="${file_mode:-$FILE_MODE}"
        dir_mode="${dir_mode:-$DIR_MODE}"
    elif ((!definition_requested && (do_mount || do_unmount || do_enable || do_disable))); then
        err "Share '$name' is not configured."
        return 1
    fi

    ((do_mount + do_unmount <= 1)) || { err "--mount and --unmount are mutually exclusive."; return 2; }
    ((do_enable + do_disable <= 1)) || { err "--enable and --disable are mutually exclusive."; return 2; }

    if ((existing && ! definition_requested && ! overwrite)); then
        # Existing share: apply only the explicitly requested actions.
        ((do_mount || do_unmount || do_enable || do_disable)) || {
            log "Share '$name' is already configured. Specify --mount, --enable, --unmount or --disable to change its state."
            return 0
        }
    else
        [[ -n "$dsm_ip" ]] || prompt_value "Enter DSM IP or hostname: " dsm_ip || return 2
        validate_host "$dsm_ip" || { err "Invalid DSM hostname or IP."; return 2; }

        if ((existing && ! overwrite)); then
            if [[ -t 0 ]]; then
                confirm "Share '$name' already exists. Overwrite its configuration and credentials?" || return 1
            else
                err "Share '$name' already exists. Use --overwrite to replace it."
                return 1
            fi
        fi

        if ((existing)); then
            # Preserve the identity of an existing definition when overwriting it.
            [[ -n "$share_id" ]] || { err "Could not determine the existing share UUID."; return 1; }
        else
            share_id="${requested_id:-$(new_share_id)}"
            [[ ! -e $(share_config_path "$share_id") && ! -L $(share_config_path "$share_id") &&
               ! -e $(share_credentials_path "$share_id") && ! -L $(share_credentials_path "$share_id") ]] || {
                err "Share ID already has local files; inspect before retrying."
                return 1
            }
        fi
        config_file="$(share_config_path "$share_id")"
        file_mode="${file_mode:-0666}"
        dir_mode="${dir_mode:-0777}"
        if [[ -z "$mount_point" ]]; then
            if ((existing)); then
                # Keep the current mount point unless explicitly changed.
                read_record "$config_file" share || return 1
                mount_point="$MOUNT_POINT"
            else
                mount_point="$MOUNT_BASE/${name}-${share_id}"
            fi
            if [[ -t 0 && ! $existing -eq 1 ]]; then
                prompt_value "Enter mount point" mount_point "$mount_point" || return 2
            fi
        fi
        [[ $mount_point == "$MOUNT_BASE"/* && $mount_point != *\\* ]] && validate_mount_point "$mount_point" || { err "Mount point must be under /mnt/nas."; return 2; }
        if ((existing)) && [[ $mount_point != "$old_mount_point" || $dsm_ip != "$DSM_IP" ]]; then
            local check_rc=0
            mountpoint -q "$old_mount_point" || check_rc=$?
            ((check_rc == 32)) || { err "Existing path is mounted or cannot be verified."; return 1; }
        fi
        [[ -n "$username" ]] || prompt_value "Enter DSM username: " username || return 2
        [[ $username != *[[:cntrl:]]* && -n "$username" && "$username" != *$'\n'* && "$username" != *$'\r'* ]] || { err "Invalid username."; return 2; }

        if ((password_stdin)); then
            IFS= read -r password || { err "Could not read password from stdin."; return 2; }
        else
            prompt_secret password || return 2
        fi
        [[ -n "$password" && "$password" != *$'\n'* && "$password" != *$'\r'* ]] || { unset password; err "Password must be non-empty and cannot contain newline characters."; return 2; }

        [[ $mount_point == "$(realpath -m -- "$mount_point")" && $mount_point != *,* ]] || {
            err "Use a canonical path without symlinks or commas."; return 1;
        }
        for cfg in "$CONFIG_DIR"/*.conf; do
            [[ -e $cfg ]] || continue
            read_record "$cfg" share || return 1
            if [[ $SHARE_ID != "$share_id" && ( $MOUNT_POINT == "$mount_point" || ( $DSM_IP == "$dsm_ip" && $SHARE_NAME == "$name" ) ) ]]; then
                err "Mount path or endpoint already registered."; return 1
            fi
        done
        [[ -d $mount_point ]] || install -d -m 755 "$mount_point" || return 1
        cred_file="$(share_credentials_path "$share_id")"
        tmp_config="$(mktemp "$CONFIG_DIR/.share.XXXXXX")" || { unset password; return 1; }
        tmp_cred="$(mktemp "$CREDENTIALS_DIR/.cred.XXXXXX")" || { rm -f "$tmp_config"; unset password; return 1; }
        if [[ -e "$config_file" ]]; then
            backup_config="$(mktemp "$CONFIG_DIR/.share-backup.XXXXXX")" || { rm -f "$tmp_config" "$tmp_cred"; unset password; return 1; }
            cp -p -- "$config_file" "$backup_config" || { rm -f "$tmp_config" "$tmp_cred" "$backup_config"; unset password; return 1; }
        fi
        if [[ -e "$cred_file" ]]; then
            backup_cred="$(mktemp "$CREDENTIALS_DIR/.cred-backup.XXXXXX")" || { rm -f "$tmp_config" "$tmp_cred" "$backup_config"; unset password; return 1; }
            cp -p -- "$cred_file" "$backup_cred" || { rm -f "$tmp_config" "$tmp_cred" "$backup_config" "$backup_cred"; unset password; return 1; }
        fi

        {
            printf 'SHARE_ID=%q\n' "$share_id"
            printf 'DSM_IP=%q\n' "$dsm_ip"
            printf 'SHARE_NAME=%q\n' "$name"
            printf 'MOUNT_POINT=%q\n' "$mount_point"
            printf 'USERNAME=%q\n' "$username"
            printf 'FILE_MODE=%q\n' "$file_mode"
            printf 'DIR_MODE=%q\n' "$dir_mode"
        } > "$tmp_config" || return 1
        {
            printf 'username=%s\n' "$username"
            printf 'password=%s\n' "$password"
        } > "$tmp_cred" || return 1
        unset password
        chmod 600 "$tmp_config" "$tmp_cred" || {
            rm -f "$tmp_config" "$tmp_cred"
            err "Failed to secure temporary share files."
            return 1
        }
        if ! mv -f "$tmp_config" "$config_file"; then
            rm -f "$tmp_config" "$tmp_cred" "$backup_config" "$backup_cred"
            err "Failed to install share configuration."
            return 1
        fi
        if ! mv -f "$tmp_cred" "$cred_file"; then
            if [[ -n "$backup_config" ]]; then mv -f "$backup_config" "$config_file"; else rm -f -- "$config_file"; fi
            rm -f "$tmp_config" "$tmp_cred" "$backup_cred"
            err "Credential installation failed; previous share configuration was restored."
            return 1
        fi
        local unit="$SYSTEMD_DIR/$(share_service_name "$share_id")" backup_unit=""
        if [[ -e $unit ]]; then
            backup_unit="$(mktemp "$SYSTEMD_DIR/.unit-backup.XXXXXX")" && cp -p "$unit" "$backup_unit" || {
                err "Files committed but unit backup failed. Repair required for $share_id."; return 1;
            }
        fi
        if ! create_systemd_service "$share_id"; then
            local dest backup failed=0
            for dest in "$unit" "$config_file" "$cred_file"; do
                case "$dest" in
                    "$unit") backup=$backup_unit ;;
                    "$config_file") backup=$backup_config ;;
                    *) backup=$backup_cred ;;
                esac
                if [[ -n $backup ]]; then mv -f -- "$backup" "$dest" || failed=1
                else rm -f -- "$dest" || failed=1; fi
            done
            systemctl daemon-reload || failed=1
            err "Service setup failed for $share_id. Rollback attempted."
            ((failed == 0)) || err "Check restored files and systemd state manually."
            return 1
        fi
        rm -f -- "$backup_config" "$backup_cred" "$backup_unit"
        report_resource share "$share_id" || return 1
        log "Share '$name' configured (id=$share_id)."
    fi

    # Retain registration lock through startup policy and unit changes.
    # systemd callbacks take attachments.lock only; never hold that lock
    # while synchronously starting or stopping a service.
    # Apply requested state changes using the unique share ID.
    if [[ -n "$share_id" ]]; then
        name="$share_id"
        SHARE_ID="$share_id"
        report_resource share "$share_id" || return 1
    fi
    if ((do_mount)); then
        mount_share_core "$name" || return $?
    fi
    if ((do_enable)); then
        [[ -f "$SYSTEMD_DIR/$(share_service_name "$name")" ]] || create_systemd_service "$name" || return 1
        enable_systemd_service "$name" || {
            err "Share configured, but systemd could not enable/start it. Check: systemctl status $(share_service_name "$name")"
            return 1
        }
        log "Startup enabled and service started for '$name'."
    fi
    if ((do_unmount)); then
        unmount_share_core "$name" || return $?
    fi
    if ((do_disable)); then
        disable_systemd_service "$share_id" || {
            err "Could not stop/disable $(share_service_name "$name"). Share configuration was retained."
            return 1
        }
        log "Startup disabled and service stopped for '$name'."
    fi
)

# ------------------------------------------------------------
# Guest attachments
# Lifecycle: configure -> attach -> enable startup
# ------------------------------------------------------------

attachment_config_path() {
    printf '%s/%s.conf' "$ATTACHMENTS_DIR" "$1"
}

attachment_service_name() {
    printf 'share-attachment@%s.service' "$1"
}

new_attachment_id() {
    new_share_id
}

acquire_attachment_lock() {
    local fd_var="$1" fd
    exec {fd}>"$LOCK_DIR/attachments.lock" || { err "Could not open attachment operation lock."; return 1; }
    flock -w 30 -x "$fd" || { exec {fd}>&-; err "Could not acquire attachment operation lock."; return 1; }
    printf -v "$fd_var" "%s" "$fd"
}

validate_vmid() {
    [[ "${1:-}" =~ ^[1-9][0-9]{0,8}$ ]] || {
        err "Invalid VMID. Use a positive numeric Proxmox guest ID."
        return 1
    }
}

validate_guest_path() {
    local path="${1:-}"
    validate_mount_point "$path"
}

validate_subdir() {
    local path="${1:-}" part
    [[ $path != *[[:cntrl:]]* && "$path" != /* && "$path" != *','* && "$path" != *$'\n'* && "$path" != *$'\r'* ]] || return 1
    IFS='/' read -r -a _subdir_parts <<< "$path"
    for part in "${_subdir_parts[@]}"; do
        [[ "$part" != ".." ]] || return 1
    done
    return 0
}

get_free_guest_slot() {
    local type="$1" vmid="$2" config slot
    if [[ "$type" == "lxc" ]]; then
        config="$(pct config "$vmid" 2>/dev/null)" || return 1
        for slot in $(seq 0 255); do
            grep -qE "^mp${slot}:" <<< "$config" || { printf '%s' "$slot"; return 0; }
        done
    else
        config="$(qm config "$vmid" 2>/dev/null)" || return 1
        config+=$'\n'"$(qm config "$vmid" --current 1 2>/dev/null)" || return 1
        for slot in $(seq 0 9); do
            grep -qE "^virtiofs${slot}:" <<< "$config" || { printf '%s' "$slot"; return 0; }
        done
    fi
    err "No free attachment slot is available for $type guest $vmid."
    return 1
}

get_local_pve_node() {
    local node
    if [[ -r /etc/pve/.members ]]; then
        node="$(python3 -c 'import json; d=json.load(open("/etc/pve/.members")); print(next((n for n,v in d.get("nodelist", d.get("nodes", {})).items() if v.get("local")), ""))' 2>/dev/null || true)"
        [[ -n "$node" ]] && { printf '%s' "$node"; return 0; }
    fi
    hostname -s
}

require_local_guest() {
    local type="$1" vmid="$2" node
    node="$(get_local_pve_node)" || return 1
    python3 - "$type" "$vmid" "$node" <<'PY_OWNER' || { err "Guest $vmid is not confirmed as a local $type guest; refusing mutation."; return 1; }
import json,sys
try:
    with open("/etc/pve/.vmlist", encoding="utf-8") as stream:
        guest=json.load(stream)["ids"][sys.argv[2]]
    expected="qemu" if sys.argv[1]=="vm" else "lxc"
    if not sys.argv[3] or guest["node"] != sys.argv[3] or guest["type"] != expected:
        sys.exit(1)
except (OSError,ValueError,TypeError,KeyError):
    sys.exit(1)
PY_OWNER
}

guest_instance() {
    local type="$1" vmid="$2" node
    node="$(get_local_pve_node)" || return 1
    /usr/bin/python3 -E -s -B "${SCRIPT_PATH%/*}/guest_identity.py" read "$node" "$type" "$vmid"
}

require_attachment_instance() {
    local actual
    [[ ${GUEST_INSTANCE:-} =~ ^[a-f0-9]{64}$ ]] || { err "Attachment has no adopted guest identity."; return 1; }
    actual="$(guest_instance "$TYPE" "$VMID")" || return 1
    [[ "$actual" == "$GUEST_INSTANCE" ]] || { err "Guest identity changed; refusing attachment operation."; return 1; }
}

load_attachment() {
    local id="$1" file
    [[ "$id" =~ ^[a-fA-F0-9]{32}$ ]] || { err "Invalid attachment ID."; return 2; }
    file="$(attachment_config_path "$id")"
    [[ -f "$file" && ! -L "$file" ]] || { err "Attachment '$id' is not configured."; return 1; }
    # Records are generated by this script and stored in the root-managed pmxcfs directory.
    read_record "$file" attachment || return 1
    validate_subdir "$SUBDIR" || return 1
    if [[ $TYPE == lxc ]]; then validate_guest_path "$GUEST_PATH" || return 1; fi
    [[ -z $DIRID || $DIRID =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || return 1
    [[ $ATTACHED =~ ^[01]$ && ( $ATTACHED == 0 || $SLOT =~ ^[0-9]+$ ) ]] || return 1
    [[ "${ATTACHMENT_ID:-}" == "$id" && "${TYPE:-}" =~ ^(lxc|vm)$ && "${VMID:-}" =~ ^[1-9][0-9]{0,8}$ && -n "${SHARE_ID:-}" ]] || {
        err "Attachment record '$id' is invalid."
        return 1
    }
}

save_attachment() {
    local file tmp
    file="$(attachment_config_path "$ATTACHMENT_ID")"
    tmp="$(mktemp "$ATTACHMENTS_DIR/.attachment.XXXXXX")" || return 1
    if ! {
        printf 'ATTACHMENT_ID=%q\n' "$ATTACHMENT_ID"
        printf 'TYPE=%q\n' "$TYPE"
        printf 'VMID=%q\n' "$VMID"
        printf 'SHARE_NAME=%q\n' "$SHARE_NAME"
        printf 'SHARE_ID=%q\n' "$SHARE_ID"
        printf 'SUBDIR=%q\n' "${SUBDIR:-}"
        printf 'GUEST_PATH=%q\n' "${GUEST_PATH:-}"
        printf 'HOST_PATH=%q\n' "${HOST_PATH:-}"
        printf 'ATTACHED=%q\n' "${ATTACHED:-0}"
        printf 'SLOT=%q\n' "${SLOT:-}"
        printf 'DIRID=%q\n' "${DIRID:-}"
        printf 'TAG=%q\n' "${TAG:-}"
        printf 'GUEST_INSTANCE=%q\n' "${GUEST_INSTANCE:-}"
    } > "$tmp" || ! mv -f "$tmp" "$file"; then
        rm -f "$tmp"
        err "Could not save attachment configuration."
        return 1
    fi
}

migrate_legacy_attachment_records() (
    local registration_fd lock_fd cfg old_file id
    exec {registration_fd}>"$LOCK_DIR/registration.lock" || return 1
    flock -w 30 -x "$registration_fd" || { err "Registration busy."; return 1; }
    acquire_attachment_lock lock_fd || return 1
    # The subshell owns the lock FD; exit closes it without leaking a RETURN trap.
    shopt -s nullglob
    for cfg in "$ATTACHMENTS_DIR"/*.conf; do
        unset ATTACHMENT_ID TYPE VMID SHARE_NAME SHARE_ID SLOT GUEST_PATH DIRID TAG HOST_PATH GUEST_INSTANCE
        read_record "$cfg" attachment || { err "Invalid attachment record $cfg"; return 1; }
        [[ -n "${ATTACHMENT_ID:-}" ]] && continue
        if [[ $TYPE == lxc ]]; then validate_guest_path "$GUEST_PATH" || return 1; fi
        [[ "${TYPE:-}" =~ ^(lxc|vm)$ && "${VMID:-}" =~ ^[1-9][0-9]{0,8}$ && -n "${SHARE_ID:-}" && -n "${SLOT:-}" && -n "${HOST_PATH:-}" ]] || continue
        old_file="$cfg"
        id="$(printf '%s' "legacy:${cfg##*/}" | sha256sum | cut -c1-32)" || return 1
        if [[ -e $(attachment_config_path "$id") ]]; then
            err "Migration target exists for $cfg. Compare records before cleanup."; return 1
        fi
        ATTACHMENT_ID="$id"
        local old_share="$SHARE_ID" root
        root="$(load_share_config "$old_share" && printf '%s' "$MOUNT_POINT")" || return 1
        if [[ $HOST_PATH == "$root" ]]; then SUBDIR=""
        elif [[ $HOST_PATH == "$root/"* ]]; then SUBDIR=${HOST_PATH#"$root/"}
        else err "Cannot infer relative path for $cfg"; return 1; fi
        validate_subdir "$SUBDIR" || return 1
        ATTACHED=1
        GUEST_PATH="${GUEST_PATH:-}"
        DIRID="${DIRID:-}"
        TAG="${TAG:-}"
        save_attachment || { shopt -u nullglob; return 1; }
        rm -f -- "$old_file" || { shopt -u nullglob; err "Migrated legacy attachment '$id' but could not remove its old record '$old_file'."; return 1; }
        log "Migrated legacy attachment to ID $id."
    done
    shopt -u nullglob
)

configure_attachment() (
    local name="" vmid="" type="" subdir="" guest_path="" id="" requested_id="" cfg target_share_id target_share_name expected_instance="" instance=""
    local registration_fd
    exec {registration_fd}>"$LOCK_DIR/registration.lock" || return 1
    flock -w 30 -x "$registration_fd" || return 1
    local lock_fd
    acquire_attachment_lock lock_fd || return 1
    while (($#)); do
        case "$1" in
            --instance) (($# >= 2)) && [[ $2 =~ ^[a-f0-9]{64}$ && -z $expected_instance ]] || return 2; expected_instance="$2"; shift 2 ;;
            --id) (($# >= 2)) && [[ $2 =~ ^[a-f0-9]{32}$ && -z $requested_id ]] || { err "--id requires one lowercase 32-hex attachment ID."; return 2; }; requested_id="$2"; shift 2 ;;
            --share|--name) (($# >= 2)) || { err "$1 requires a value."; return 2; }; name="$2"; shift 2 ;;
            --vmid) (($# >= 2)) || { err "--vmid requires a value."; return 2; }; vmid="$2"; shift 2 ;;
            --type) (($# >= 2)) || { err "--type requires lxc or vm."; return 2; }; type="$2"; shift 2 ;;
            --subdir) (($# >= 2)) || { err "--subdir requires a relative path."; return 2; }; subdir="$2"; shift 2 ;;
            --guest-path) (($# >= 2)) || { err "--guest-path requires a value."; return 2; }; guest_path="$2"; shift 2 ;;
            *) err "Unknown attachment option: $1"; return 2 ;;
        esac
    done
    [[ -n "$name" ]] || prompt_value "Share name or UUID: " name || return 2
    [[ -n "$vmid" ]] || prompt_value "Guest VMID: " vmid || return 2
    [[ -n "$type" ]] || prompt_value "Guest type (lxc/vm): " type || return 2
    [[ "$type" == lxc || "$type" == vm ]] || { err "Guest type must be lxc or vm."; return 2; }
    validate_share_name "$name" && validate_vmid "$vmid" && validate_subdir "$subdir" || {
        err "Subdirectory must be a relative path without '..' components, commas or newlines. Use an empty value for the share root."
        return 2
    }
    [[ $subdir != . ]] || subdir=""
    if [[ $type == vm && -n $guest_path ]]; then
        [[ $guest_path == /mnt/* && $guest_path != *\\* ]] && validate_guest_path "$guest_path" || { err "Invalid VM guest path."; return 2; }
    fi
    if [[ "$type" == lxc ]]; then
        [[ -n "$guest_path" ]] || prompt_value "Guest mount path (absolute): " guest_path || return 2
        [[ $guest_path == /mnt/* && $guest_path != *\\* ]] && validate_guest_path "$guest_path" || { err "Guest path must be under /mnt and cannot contain commas or newlines."; return 2; }
    fi

    require_local_guest "$type" "$vmid" || return 1
    instance="$(guest_instance "$type" "$vmid")" || return 1
    [[ -z $expected_instance || $instance == "$expected_instance" ]] || { err "Guest instance changed."; return 1; }
    load_share_config "$name" || return 1
    name="$SHARE_NAME"
    target_share_id="$SHARE_ID"
    target_share_name="$SHARE_NAME"
    mkdir -p "$ATTACHMENTS_DIR" || return 1

    # Prevent exact duplicate definitions while allowing multiple subdirectories
    # from the same share to be configured for one guest.
    shopt -s nullglob
    for cfg in "$ATTACHMENTS_DIR"/*.conf; do
        [[ -f "$cfg" && ! -L "$cfg" ]] || continue
        unset ATTACHMENT_ID TYPE VMID SHARE_NAME SHARE_ID SUBDIR GUEST_PATH HOST_PATH ATTACHED SLOT DIRID TAG GUEST_INSTANCE
        read_record "$cfg" attachment || { err "Invalid attachment record $cfg"; return 1; }
        if [[ "${TYPE:-}" == "$type" && "${VMID:-}" == "$vmid" && "${SHARE_ID:-}" == "$target_share_id" && "${SUBDIR:-}" == "$subdir" && "${GUEST_PATH:-}" == "$guest_path" ]]; then
            shopt -u nullglob
            err "This exact attachment definition already exists (id=${ATTACHMENT_ID:-unknown})."
            return 1
        fi
    done
    shopt -u nullglob

    id="${requested_id:-$(new_attachment_id)}"
    [[ ! -e $(attachment_config_path "$id") && ! -L $(attachment_config_path "$id") ]] || { err "Attachment ID already exists."; return 1; }
    ATTACHMENT_ID="$id" TYPE="$type" VMID="$vmid" SHARE_NAME="$target_share_name" SHARE_ID="$target_share_id"
    SUBDIR="$subdir" GUEST_PATH="$guest_path" HOST_PATH="" ATTACHED=0 SLOT="" DIRID="" TAG="" GUEST_INSTANCE="$instance"
    require_attachment_instance || return 1
    save_attachment || return 1
    report_resource attachment "$id" || return 1
    log "Attachment configured (id=$id). No guest mount/device has been created yet."
)

lxc_slot_matches() {
    local value=${1#*: } host=$2 guest=$3 first
    first=${value%%,*}
    [[ ${first#volume=} == "$host" && ",$value," == *",mp=$guest,"* ]]
}

vm_slot_matches() {
    local value=${1#*: }
    [[ -n $2 && ( ${value%%,*} == "dirid=$2" || ${value%%,*} == "$2" ) ]]
}

# Only a single, matching local mapping may be removed by this node.
verify_local_mapping() {
    local tag=$1 path=$2 node
    [[ $tag =~ ^[A-Za-z0-9._-]+$ && $tag != . && $tag != .. ]] || return 1
    node="$(get_local_pve_node)" || return 1
    pvesh get "/cluster/mapping/dir/$tag" --output-format json | python3 -c '
import sys,json
rows=json.load(sys.stdin)["map"]
if len(rows)!=1: sys.exit(1)
row=rows[0]
if isinstance(row,str): row=dict(x.split("=",1) for x in row.split(","))
sys.exit(0 if row["node"]==sys.argv[1] and row["path"]==sys.argv[2] else 1)' "$node" "$path"
}

require_stopped_attachment_guest() {
    local type="$1" vmid="$2" status
    if [[ $type == lxc ]]; then status="$(pct status "$vmid")" || return 1
    else status="$(qm status "$vmid")" || return 1; fi
    [[ $status == "status: stopped" ]] || { err "Queued attachment action requires a stopped guest."; return 1; }
}

attach_configured_attachment() (
    local lock_fd
    acquire_attachment_lock lock_fd || return 1
    # The subshell owns the lock FD; exit closes it without leaking a RETURN trap.
    local id="$1" guest_config="" slot="" node="" dirid="" host_path="" real_mount="" real_path="" current=""
    load_attachment "$id" || return $?
    [[ ( $TYPE == vm && -z $GUEST_PATH ) || ( $GUEST_PATH == /mnt/* && $GUEST_PATH != *\\* ) ]] && { [[ -z $GUEST_PATH ]] || validate_guest_path "$GUEST_PATH"; } || { err "Guest mount must be under /mnt."; return 1; }
    require_local_guest "$TYPE" "$VMID" || return 1
    require_attachment_instance || return 1
    if [[ ${2:-} == --require-stopped ]]; then require_stopped_attachment_guest "$TYPE" "$VMID" || return 1; fi
    if [[ ${2:-} == --defer ]]; then
        [[ $TYPE == vm && $(qm status "$VMID") == "status: running" ]] || return 1
    fi
    report_resource attachment "$id" || return 1
    local saved_id="$ATTACHMENT_ID" saved_type="$TYPE" saved_vmid="$VMID" saved_share_id="$SHARE_ID" saved_subdir="${SUBDIR:-}" saved_guest_path="${GUEST_PATH:-}"
    load_share_config "$saved_share_id" || return 1
    [[ "$SHARE_ID" == "$saved_share_id" ]] || { err "Configured share identity mismatch."; return 1; }
    [[ "$MOUNT_POINT" == "$MOUNT_BASE"/* && "$MOUNT_POINT" == "$(realpath -m -- "$MOUNT_POINT")" ]] || { err "Host share outside managed mount root."; return 1; }
    mountpoint -q "$MOUNT_POINT" || { err "Share '$SHARE_NAME' is not mounted. Run: $SCRIPT_PATH mount $SHARE_ID"; return 1; }
    verify_share_mount || { err "Refusing to attach: host mount does not contain the configured SMB share."; return 1; }
    real_mount="$(realpath -e "$MOUNT_POINT")" || return 1
    if [[ -n "$saved_subdir" ]]; then
        host_path="$MOUNT_POINT/$saved_subdir"
    else
        host_path="$MOUNT_POINT"
    fi
    real_path="$(realpath -e "$host_path")" || { err "Configured subdirectory '$saved_subdir' does not exist in the mounted share."; return 1; }
    [[ "$real_path" == "$real_mount" || "$real_path" == "$real_mount"/* ]] || { err "Subdirectory resolves outside the configured share; refusing attachment."; return 1; }
    host_path="$real_path"

    [[ $host_path != *,* ]] || { err "Invalid host path."; return 1; }
    if [[ "$saved_type" == lxc ]]; then
        guest_config="$(pct config "$saved_vmid" 2>/dev/null)" || { err "LXC $saved_vmid does not exist or its configuration cannot be read."; return 1; }
        if [[ "${ATTACHED:-0}" == 1 ]]; then
            current="$(grep -E "^mp${SLOT}:" <<< "$guest_config" || true)"
            lxc_slot_matches "$current" "$host_path" "$saved_guest_path" || { err "Attachment state says attached, but LXC slot mp${SLOT} does not match. Reconcile it manually."; return 1; }
            log "Attachment '$id' is already attached."
            return 0
        fi
        if grep -E '^mp[0-9]+:' <<< "$guest_config" | grep -Fq -- "$host_path"; then
            err "This host path already appears in LXC $saved_vmid configuration; refusing to create a duplicate."
            return 1
        fi
        while IFS= read -r current; do
            current_value="${current#*: }"
            if [[ ",$current_value," == *",mp=$saved_guest_path,"* ]]; then
                err "Guest path '$saved_guest_path' is already used by another LXC mount in guest $saved_vmid."
                return 1
            fi
        done < <(grep -E '^mp[0-9]+:' <<< "$guest_config" || true)
    else
        command -v pvesh >/dev/null 2>&1 && command -v qm >/dev/null 2>&1 || { err "pvesh and qm are required for VM VirtIO-FS attachments."; return 1; }
        guest_config="$(qm config "$saved_vmid" 2>/dev/null)" || { err "VM $saved_vmid does not exist or its configuration cannot be read."; return 1; }
        dirid="${DIRID:-sm${saved_id:0:12}}"
        if [[ "${ATTACHED:-0}" == 1 ]]; then
            current="$(grep -E "^virtiofs${SLOT}:" <<< "$guest_config" || true)"
            vm_slot_matches "$current" "$dirid" && verify_local_mapping "$dirid" "$host_path" || { err "Attachment state says attached, but VM VirtIO-FS slot virtiofs${SLOT} does not match. Reconcile it manually."; return 1; }
            log "Attachment '$id' is already attached."
            return 0
        fi
        node="$(get_local_pve_node)"
        [[ -n "$node" ]] || { err "Could not determine the local Proxmox node name."; return 1; }
    fi
    slot="$(get_free_guest_slot "$saved_type" "$saved_vmid")" || return 1

    if [[ "$saved_type" == lxc ]]; then
        require_attachment_instance || return 1
        pct set "$saved_vmid" "--mp${slot}" "${host_path},mp=${saved_guest_path}" || { err "Failed to add LXC bind mount."; return 1; }
        TAG=""
    else
        require_attachment_instance || return 1
        pvesh create /cluster/mapping/dir --id "$dirid" --description "Share Manager $SHARE_NAME for VM $saved_vmid" --map "node=$node,path=$host_path" || { err "Failed to create Proxmox directory mapping '$dirid'."; return 1; }
        require_attachment_instance || return 1
        qm set "$saved_vmid" "--virtiofs${slot}" "dirid=${dirid},cache=auto" || {
            err "Check mapping $dirid and guest configuration before retrying."
            err "Failed to add VirtIO-FS device to VM $saved_vmid."
            return 1
        }
        TAG="$dirid"
    fi

    if [[ $saved_type == lxc ]]; then
        guest_config="$(pct config "$saved_vmid")" &&
            current="$(grep "^mp$slot:" <<< "$guest_config")" &&
            lxc_slot_matches "$current" "$host_path" "$saved_guest_path" || {
                err "LXC update unverified. Inspect mp$slot before retrying."; return 1;
            }
    else
        guest_config="$(qm config "$saved_vmid")" &&
            current="$(grep "^virtiofs$slot:" <<< "$guest_config")" &&
            vm_slot_matches "$current" "$dirid" && verify_local_mapping "$dirid" "$host_path" || {
                err "VM update unverified. Inspect virtiofs$slot and $dirid before retrying."; return 1;
            }
    fi
    ATTACHMENT_ID="$saved_id" TYPE="$saved_type" VMID="$saved_vmid" SHARE_ID="$saved_share_id"
    SHARE_NAME="$SHARE_NAME" SUBDIR="$saved_subdir" GUEST_PATH="$saved_guest_path"
    HOST_PATH="$host_path" ATTACHED=1 SLOT="$slot" DIRID="$dirid" TAG="${TAG:-}"
    require_attachment_instance || return 1
    save_attachment || {
        err "Guest edit succeeded but record write failed. Inspect guest $saved_vmid slot $slot and mapping $dirid before retrying."
        return 1
    }
    log "Attachment '$id' attached to $saved_type guest $saved_vmid (slot=$slot, host-path=$host_path)."
    [[ "$saved_type" != vm ]] || log "Inside the VM, mount VirtIO-FS with: mount -t virtiofs $TAG /your/mount-point"
)

detach_configured_attachment() (
    local lock_fd
    acquire_attachment_lock lock_fd || return 1
    # The subshell owns the lock FD; exit closes it without leaking a RETURN trap.
    local id="$1" guest_config="" current="" saved_id saved_type saved_vmid saved_slot saved_dirid saved_host saved_guest
    load_attachment "$id" || return $?
    require_local_guest "$TYPE" "$VMID" || return 1
    require_attachment_instance || return 1
    if [[ ${2:-} == --require-stopped ]]; then require_stopped_attachment_guest "$TYPE" "$VMID" || return 1; fi
    if [[ ${2:-} == --cancel-pending ]]; then
        [[ $TYPE == vm && "$ATTACHED" == 1 && $SLOT =~ ^[0-9]$ && -n $DIRID ]] || return 1
        current="$(qm config "$VMID" --current 1)" || return 1
        if grep -qE "^virtiofs${SLOT}:" <<< "$current" || grep -Fq -- "$DIRID" <<< "$current"; then
            err "Device is already active; normal stopped-guest detach required."; return 1
        fi
    fi
    report_resource attachment "$id" || return 1
    if [[ ${ATTACHED:-0} != 1 ]]; then
        if [[ $TYPE == lxc ]]; then
            guest_config="$(pct config "$VMID")" || return 1
            if grep -E '^mp[0-9]+:' <<< "$guest_config" | grep -F -- "mp=$GUEST_PATH" >/dev/null; then
                err "Guest path still present. Reconcile before retrying."; return 1
            fi
        else
            guest_config="$(qm config "$VMID")" || return 1
            if grep -E '^virtiofs[0-9]+:' <<< "$guest_config" | grep -F -- "sm${id:0:12}" >/dev/null; then
                err "VM device still present. Reconcile before retrying."; return 1
            fi
        fi
        log "Attachment '$id' is already detached."
        return 0
    fi
    saved_id="$ATTACHMENT_ID"; saved_type="$TYPE"; saved_vmid="$VMID"; saved_slot="$SLOT"; saved_dirid="${DIRID:-}"; saved_host="$HOST_PATH"; saved_guest="${GUEST_PATH:-}"
    [[ "$saved_slot" =~ ^[0-9]+$ && -n "$saved_host" ]] || { err "Attachment state is invalid; refusing to modify guest configuration."; return 1; }

    if [[ "$saved_type" == lxc ]]; then
        guest_config="$(pct config "$saved_vmid" 2>/dev/null)" || { err "Could not read LXC $saved_vmid configuration."; return 1; }
        current="$(grep -E "^mp${saved_slot}:" <<< "$guest_config" || true)"
        [[ -n "$current" ]] || { err "LXC mount slot mp$saved_slot is absent; refusing an unverified detach."; return 1; }
        lxc_slot_matches "$current" "$saved_host" "$saved_guest" || { err "LXC mount slot mp$saved_slot no longer matches this attachment."; return 1; }
        require_attachment_instance || return 1
        pct set "$saved_vmid" --delete "mp$saved_slot" || { err "Failed to remove LXC mount slot mp$saved_slot."; return 1; }
        guest_config="$(pct config "$saved_vmid")" || return 1
        if grep -q "^mp$saved_slot:" <<< "$guest_config"; then err "LXC slot remains present."; return 1; fi
    else
        guest_config="$(qm config "$saved_vmid" 2>/dev/null)" || { err "Could not read VM $saved_vmid configuration."; return 1; }
        current="$(grep -E "^virtiofs${saved_slot}:" <<< "$guest_config" || true)"
        [[ -n $saved_dirid ]] || { err "Missing directory mapping identity."; return 1; }
        if [[ -n "$current" ]]; then
            vm_slot_matches "$current" "$saved_dirid" || { err "VM VirtIO-FS slot virtiofs$saved_slot no longer matches this attachment."; return 1; }
            verify_local_mapping "$saved_dirid" "$saved_host" || { err "Unverified or shared VM mapping."; return 1; }
            require_attachment_instance || return 1
            qm set "$saved_vmid" --delete "virtiofs$saved_slot" || { err "Failed to remove VM VirtIO-FS slot virtiofs$saved_slot."; return 1; }
        else
            log "VM VirtIO-FS device is already absent; reconciling attachment state and mapping."
        fi
        if [[ -n "$saved_dirid" ]]; then
            guest_config="$(qm config "$saved_vmid")" || return 1
            if grep -q "^virtiofs$saved_slot:" <<< "$guest_config" ||
               grep -E '^virtiofs[0-9]+:' <<< "$guest_config" | grep -F -- "$saved_dirid" >/dev/null; then
                err "VM device still present. Mapping retained."; return 1
            fi
            if [[ ${2:-} == --cancel-pending ]]; then
                current="$(qm config "$saved_vmid" --current 1)" || return 1
                if grep -Fq -- "$saved_dirid" <<< "$current"; then
                    err "Device activated concurrently. Mapping retained."; return 1
                fi
            fi
            verify_local_mapping "$saved_dirid" "$saved_host" || { err "Mapping changed or unavailable."; return 1; }
            require_attachment_instance || return 1
            pvesh delete "/cluster/mapping/dir/$saved_dirid" || {
                err "VirtIO-FS device is absent, but directory mapping '$saved_dirid' could not be removed. Retry detach after fixing the mapping."
                return 1
            }
        fi
    fi
    ATTACHMENT_ID="$saved_id" TYPE="$saved_type" VMID="$saved_vmid" SLOT="" DIRID="" TAG="" HOST_PATH="" ATTACHED=0
    require_attachment_instance || return 1
    save_attachment || { err "Guest device was detached, but attachment state could not be saved. Reconcile the record manually."; return 1; }
    log "Attachment '$id' detached from $saved_type guest $saved_vmid. Configuration retained."
)

create_attachment_service() {
    local id="$1" service_file tmp_service share_id
    load_attachment "$id" || return 1
    require_local_guest "$TYPE" "$VMID" || return 1
    require_attachment_instance || return 1
    report_resource attachment "$id" || return 1
    share_id="$SHARE_ID"
    create_systemd_service "$share_id" || return 1
    service_file="$SYSTEMD_DIR/$(attachment_service_name "$id")"
    tmp_service="$(mktemp "$SYSTEMD_DIR/.share-attachment.XXXXXX")" || return 1
    cat > "$tmp_service" <<UNIT
[Unit]
Description=Attach share subdirectory to Proxmox guest ($id)
Requires=$(share_service_name "$share_id")
After=$(share_service_name "$share_id")

[Service]
Type=oneshot
ExecStart=$SCRIPT_PATH attach $id
ExecStop=$SCRIPT_PATH detach $id
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
UNIT
    chmod 644 "$tmp_service" && mv -f "$tmp_service" "$service_file" || { rm -f "$tmp_service"; return 1; }
    systemctl daemon-reload
}

enable_attachment_startup() (
    local id="$1" service registration_fd
    exec {registration_fd}>"$LOCK_DIR/registration.lock" || return 1
    flock -w 30 -x "$registration_fd" || { err "Registration busy."; return 1; }
    create_attachment_service "$id" || return 1
    service="$(attachment_service_name "$id")"
    systemctl enable "$service" || return 1
    systemctl start "$service" || return 1
    attach_configured_attachment "$id"
)

# Caller owns registration.lock. Removal must not reacquire it.
disable_attachment_startup_locked() {
    local id="$1" service
    load_attachment "$id" || return 1
    require_local_guest "$TYPE" "$VMID" || return 1
    require_attachment_instance || return 1
    report_resource attachment "$id" || return 1
    service="$(attachment_service_name "$id")"
    local unit_rc=0
    systemctl is-active --quiet "$service" || unit_rc=$?
    case "$unit_rc" in
        0) systemctl stop "$service" || return 1 ;;
        3|4) ;;
        *) err "Could not establish activity of $service."; return 1 ;;
    esac
    detach_configured_attachment "$id" || return 1
    disable_unit_policy "$service" || return 1
    log "Startup disabled for attachment '$id'."
}

disable_attachment_startup() (
    local registration_fd
    exec {registration_fd}>"$LOCK_DIR/registration.lock" || return 1
    flock -w 30 -x "$registration_fd" || { err "Registration busy."; return 1; }
    disable_attachment_startup_locked "$@"
)

remove_configured_attachment() (
    local id="$1" service registration_fd
    exec {registration_fd}>"$LOCK_DIR/registration.lock" || return 1
    flock -w 30 -x "$registration_fd" || { err "Registration busy."; return 1; }
    load_attachment "$id" || return 1
    require_local_guest "$TYPE" "$VMID" || return 1
    require_attachment_instance || return 1
    report_resource attachment "$id" || return 1
    service="$(attachment_service_name "$id")"
    disable_attachment_startup_locked "$id" || return 1
    rm -f -- "$(attachment_config_path "$id")" "$SYSTEMD_DIR/$service" || return 1
    systemctl daemon-reload || return 1
    log "Attachment '$id' configuration removed."
)

list_attachments() {
    live_inventory attachments | python3 -c '
import json,sys
data=json.load(sys.stdin)
for row in data["attachments"]:
    print("{id} | {type} {vmid} | share={share_id} | subdir=/{subdir} | guest-path={guest_path} | configured={configured} | runtime={runtime} | startup={service_enabled}".format(**row))
for issue in data["errors"]: print(issue,file=sys.stderr)
if not data["attachments"]: print("No valid attachments.")'
}

remove_share() (
    local name="" yes=0 lazy=0 registration_fd
    exec {registration_fd}>"$LOCK_DIR/registration.lock" || return 1
    flock -w 30 -x "$registration_fd" || return 1
    while (($#)); do
        case "$1" in
            --yes) yes=1; shift ;;
            --lazy) lazy=1; shift ;;
            --*) err "Unknown remove option: $1"; return 2 ;;
            *) [[ -z "$name" ]] || { err "Only one share name may be supplied."; return 2; }; name="$1"; shift ;;
        esac
    done
    if [[ -z "$name" ]]; then
        list_shares_text
        prompt_value "Enter share name or UUID to remove: " name || return 2
    fi
    name="$(printf '%s' "$name" | xargs)"
    validate_share_name "$name" || return 2
    load_share_config "$name" || return 1
    local share_id="$SHARE_ID"
    report_resource share "$share_id" || return 1
    name="$SHARE_NAME"

    local attachment attached_share_id attached_id
    shopt -s nullglob
    for attachment in "$ATTACHMENTS_DIR"/*.conf; do
        unset SHARE_ID ATTACHMENT_ID
        read_record "$attachment" attachment || { err "Invalid attachment record $attachment"; return 1; }
        attached_share_id="${SHARE_ID:-}"
        attached_id="${ATTACHMENT_ID:-$(basename "$attachment" .conf)}"
        if [[ "$attached_share_id" == "$share_id" ]]; then
            shopt -u nullglob
            err "Share '$name' is still referenced by configured attachment '$attached_id'. Remove that attachment definition first."
            return 1
        fi
    done
    shopt -u nullglob

    log "Removing share: $name"
    log "Mount point: $MOUNT_POINT"
    if (( ! yes )); then
        confirm "Continue with removal?" || return 1
    fi

    # Disable the service first. Do not delete config if unmount fails.
    disable_systemd_service "$share_id" || {
        err "Could not stop/disable the share service. Configuration and credentials retained."
        return 1
    }
    unmount_share_core "$share_id" "$lazy" || {
        err "Removal aborted: unmount failed. Configuration and credentials retained."
        return 1
    }
    rm -f -- "$(share_config_path "$share_id")" "$(share_credentials_path "$share_id")" "$SYSTEMD_DIR/$(share_service_name "$share_id")" || {
        err "Failed to remove one or more share files."
        return 1
    }
    systemctl daemon-reload || {
        err "Share files were removed, but systemd daemon-reload failed."
        return 1
    }
    log "Share '$name' removed."
    log "Mount directory retained: $MOUNT_POINT"
)

# ------------------------------------------------------------
# Interactive menu
# ------------------------------------------------------------

interactive_menu() {
    local option
    install_dependencies || return 1
    while true; do
        printf '\n================================\n PVE DSM SMB3 Share Manager\n================================\n'
        printf '1) Configure / manage share\n2) Remove share\n3) Mount share\n4) Unmount share\n5) Enable share startup\n6) Disable share startup\n7) List shares\n8) Configure guest attachment\n9) Attach configured attachment\n10) Detach attachment\n11) Enable attachment startup\n12) Disable attachment startup\n13) Remove attachment configuration\n14) List attachments\n15) Exit\n'
        read -r -p "Choose an option [1-15]: " option || return 0
        case "$option" in
            1) add_share || true ;;
            2) remove_share || true ;;
            3) mount_share_interactive || true ;;
            4) unmount_share_interactive || true ;;
            5) manage_share_state_interactive --enable || true ;;
            6) manage_share_state_interactive --disable || true ;;
            7) list_shares_text ;;
            8) configure_attachment_interactive || true ;;
            9) attachment_action_interactive attach || true ;;
            10) attachment_action_interactive detach || true ;;
            11) attachment_action_interactive enable || true ;;
            12) attachment_action_interactive disable || true ;;
            13) attachment_action_interactive remove || true ;;
            14) list_attachments ;;
            15) return 0 ;;
            *) log "Invalid option." ;;
        esac
    done
}

manage_share_state_interactive() {
    local action="$1" name=""
    list_shares_text
    prompt_value "Enter share name or UUID: " name || return 2
    validate_share_name "$name" || return 2
    add_share --name "$name" "$action"
}

configure_attachment_interactive() {
    local name="" vmid="" type="" subdir="." guest_path=""
    list_shares_text
    prompt_value "Enter share name or UUID: " name || return 2
    prompt_value "Enter guest VMID: " vmid || return 2
    prompt_value "Guest type (lxc/vm): " type || return 2
    prompt_value "Share subdirectory (relative; . = share root): " subdir "." || return 2
    if [[ "$type" == lxc ]]; then
        prompt_value "Guest mount path (absolute): " guest_path || return 2
        configure_attachment --share "$name" --vmid "$vmid" --type "$type" --subdir "$subdir" --guest-path "$guest_path"
    else
        configure_attachment --share "$name" --vmid "$vmid" --type "$type" --subdir "$subdir"
    fi
}

attachment_action_interactive() {
    local action="$1" id=""
    list_attachments
    prompt_value "Enter attachment ID: " id || return 2
    case "$action" in
        attach) attach_configured_attachment "$id" ;;
        detach) detach_configured_attachment "$id" ;;
        enable) enable_attachment_startup "$id" ;;
        disable) disable_attachment_startup "$id" ;;
        remove) remove_configured_attachment "$id" ;;
    esac
}

mount_share_interactive() {
    local name=""
    list_shares_text
    prompt_value "Enter share name or UUID to mount: " name || return 2
    validate_share_name "$name" && mount_share_core "$name"
}

unmount_share_interactive() {
    local name=""
    list_shares_text
    prompt_value "Enter share name or UUID to unmount: " name || return 2
    validate_share_name "$name" && unmount_share_core "$name"
}

# ------------------------------------------------------------
# CLI and JSON response wrapper
# ------------------------------------------------------------

usage() {
    cat <<USAGE
PVE DSM SMB3 Share Manager

Usage:
  $0                                  Interactive menu
  $0 status --json [--probe-vms] [--check-connectivity]      Local inventory, optional Linux VM agent inspection
  $0 list --json [--check-connectivity]
  $0 migrate-attachments --apply       Explicit legacy conversion (back up first)
  $0 shares --name NAME [options]     Configure a share and optionally change its state
  $0 add [options]                    Alias for shares
  $0 remove [SHARE] [--yes] [--lazy]  Remove a share
  $0 mount [NAME_OR_UUID]             Mount one share or all configured shares
  $0 unmount NAME_OR_UUID [--lazy]    Unmount one share

Attachment lifecycle (same configure / attach / enable convention as shares):
  $0 attachment --share SHARE --vmid ID --type lxc|vm --subdir RELATIVE [--guest-path PATH]
  $0 attach ATTACHMENT_ID             Attach the configured subdirectory to the guest now
  $0 detach ATTACHMENT_ID             Detach it from the guest; keep its configuration
  $0 enable-attachment ATTACHMENT_ID  Enable startup and attach it now
  $0 disable-attachment ATTACHMENT_ID Disable startup and detach it now
  $0 remove-attachment ATTACHMENT_ID  Remove the attachment definition
  $0 attachments                      List configured attachments and their states

Attachment options:
  --id ID               Explicit cluster-wide attachment ID (32 lowercase hex characters)
  --share NAME_OR_UUID  Existing configured share
  --vmid ID             Proxmox guest ID
  --type lxc|vm         Guest type
  --subdir PATH         Relative directory inside the share; '.' means share root
  --guest-path PATH     Absolute path, required for LXC and optional for VM inspection

Shares/add options:
  --id ID             Explicit cluster-wide share ID (32 lowercase hex characters)
  --name NAME         Share name or UUID (alias: --share)
  --dsm-ip HOST       DSM IP address or hostname
  --mount-point PATH  Local mount point (default: $MOUNT_BASE/NAME-UUID)
  --file-mode MODE    CIFS file permissions (default: 0666; existing value preserved)
  --dir-mode MODE     CIFS directory permissions (default: 0777; existing value preserved)
  --username USER     DSM username
  --password-stdin    Read password from stdin (one line; not an argv value)
  --overwrite         Replace an existing share configuration and credential
  --mount             Mount now
  --enable            Enable startup and start the service now
  --unmount           Unmount now
  --disable           Disable startup and stop the service now
  Defining a share without action flags does not mount or enable it.

Safety:
  --yes               Skip the share-removal confirmation only
  --lazy              Explicitly permit a lazy unmount fallback
  --json              Return a JSON envelope for CLI operations
  --check-connectivity  With list/status --json, test each share server on TCP port 445 (1s timeout)
USAGE
}

dispatch() {
    require_root || return 1
    case "$1" in
        list|attachments|status|help|-h|--help) ;;
        *) initialize_directories || return 1 ;;
    esac
    local command="${1:-}" name="" lazy=0
    shift || true
    case "$command" in
        add|shares) add_share "$@" ;;
        attachment|configure-attachment) configure_attachment "$@" ;;
        attach) [[ $# == 1 || ( $# == 2 && ( $2 == --require-stopped || $2 == --defer ) ) ]] || { err "Usage: $SCRIPT_PATH attach ATTACHMENT_ID [--require-stopped]"; return 2; }; attach_configured_attachment "$@" ;;
        detach) [[ $# == 1 || ( $# == 2 && ( $2 == --require-stopped || $2 == --cancel-pending ) ) ]] || { err "Usage: $SCRIPT_PATH detach ATTACHMENT_ID [--require-stopped]"; return 2; }; detach_configured_attachment "$@" ;;
        enable-attachment) (($# == 1)) || { err "Usage: $SCRIPT_PATH enable-attachment ATTACHMENT_ID"; return 2; }; enable_attachment_startup "$1" ;;
        disable-attachment) (($# == 1)) || { err "Usage: $SCRIPT_PATH disable-attachment ATTACHMENT_ID"; return 2; }; disable_attachment_startup "$1" ;;
        remove-attachment) (($# == 1)) || { err "Usage: $SCRIPT_PATH remove-attachment ATTACHMENT_ID"; return 2; }; remove_configured_attachment "$1" ;;
        migrate-attachments) [[ $# == 1 && $1 == --apply ]] || { err "Explicit --apply required."; return 2; }; migrate_legacy_attachment_records ;;
        attachments|status)
            local probe_vms=0 check_connectivity=0
            while (($#)); do
                case "$command:$1" in
                    status:--probe-vms) probe_vms=1 ;;
                    status:--check-connectivity) check_connectivity=1 ;;
                    *) err "Unexpected argument."; return 2 ;;
                esac
                shift
            done
            if [[ $command == attachments && $JSON_MODE == 0 ]]; then list_attachments
            else live_inventory "$command" "$check_connectivity" "$probe_vms"; fi ;;
        remove) remove_share "$@" ;;
        mount)
            while (($#)); do
                case "$1" in
                    --*) err "Unknown mount option: $1"; return 2 ;;
                    *) [[ -z "$name" ]] || { err "Only one share name may be supplied."; return 2; }; name="$1"; shift ;;
                esac
            done
            if [[ -n "$name" ]]; then validate_share_name "$name" && mount_share_core "$name"; else install_dependencies && mount_all_shares; fi
            ;;
        unmount)
            while (($#)); do
                case "$1" in
                    --lazy) lazy=1; shift ;;
                    --*) err "Unknown unmount option: $1"; return 2 ;;
                    *) [[ -z "$name" ]] || { err "Only one share name may be supplied."; return 2; }; name="$1"; shift ;;
                esac
            done
            [[ -n "$name" ]] || { err "Usage: $SCRIPT_PATH unmount SHARE [--lazy]"; return 2; }
            validate_share_name "$name" && unmount_share_core "$name" "$lazy"
            ;;
        list)
            local check_connectivity=0
            while (($#)); do
                case "$1" in
                    --check-connectivity) check_connectivity=1; shift ;;
                    --*) err "Unknown list option: $1"; return 2 ;;
                    *) err "Unexpected list argument: $1"; return 2 ;;
                esac
            done
            if ((JSON_MODE)); then
                live_inventory list "$check_connectivity"
            else
                ((check_connectivity == 0)) || { err "--check-connectivity requires --json."; return 2; }
                list_shares_text
            fi
            ;;
        help|-h|--help) usage ;;
        "") [[ -t 0 ]] || { err "No command supplied and no interactive terminal available."; return 2; }; interactive_menu ;;
        *) err "Unknown command: $command"; usage; return 2 ;;
    esac
}

main() {
    local -a args=()
    local arg tmp status
    while (($#)); do
        arg="$1"; shift
        if [[ "$arg" == "--json" ]]; then JSON_MODE=1; else args+=("$arg"); fi
    done



    if ((JSON_MODE)); then
        command -v python3 >/dev/null 2>&1 || { err "python3 is required for --json."; return 1; }
        tmp="$(mktemp)" || return 1
        MUTATION_META="$(mktemp)" || { rm -f "$tmp"; return 1; }
        dispatch "${args[@]}" >"$tmp" 2>&1
        status=$?
        local single_mount=0
        [[ ${#args[@]} == 2 && ${args[0]} == mount ]] && single_mount=1
        python3 - "$status" "$tmp" "$MUTATION_META" "$single_mount" <<'PY'
import json,sys
status=int(sys.argv[1])
with open(sys.argv[2], encoding="utf-8", errors="replace") as f:
    output=f.read()
response={"ok": status == 0, "exit_code": status, "output": output}
try:
    payload=json.loads(output)
    if isinstance(payload, dict) and ("shares" in payload or "attachments" in payload):
        response.pop("output", None)
        response.update(payload)
except (json.JSONDecodeError, TypeError):
    pass
if "output" in response:
    with open(sys.argv[3], encoding="utf-8") as meta:
        fields=meta.read().splitlines()
    if len(fields) in (2,3) and fields[0] in ("share","attachment"):
        response["resource"]={"type":fields[0],"id":fields[1]}
    if status != 0 and sys.argv[4]=="1" and len(fields)==3 and fields[0]=="share" and fields[2] in (
        "credential-missing", "access-denied", "mount-failed"):
        response["result_code"]=fields[2]
print(json.dumps(response, separators=(",", ":")))
PY
        rm -f "$tmp" "$MUTATION_META"
        return "$status"
    fi

    dispatch "${args[@]}"
}

main "$@"
