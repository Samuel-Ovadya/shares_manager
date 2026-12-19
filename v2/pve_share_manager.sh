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

# ------------------------------------------------------------
# Output and common helpers
# ------------------------------------------------------------

log() { printf '%s\n' "$*"; }
err() { printf 'ERROR: %s\n' "$*" >&2; }

require_root() {
    if [[ "$EUID" -ne 0 ]]; then
        err "Run this script as root."
        return 1
    fi
}

initialize_directories() {
    install -d -o root -g root -m 700 /etc/share_manager
    install -d -o root -g root -m 700 "$CONFIG_DIR" "$CREDENTIALS_DIR"
    install -d -o root -g root -m 755 "$MOUNT_BASE"
    # /etc/pve is pmxcfs: create directories without chmod/chown.
    mkdir -p "$ATTACHMENTS_DIR"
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
    [[ -n "$host" && "$host" != *"/"* && "$host" != *[$'\n\r\t ']* ]]
}

validate_mount_point() {
    local path="${1:-}"
    [[ "$path" == /* && "$path" != "/" && "$path" != *$'\n'* && "$path" != *$'\r'* ]]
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
        # shellcheck source=/dev/null
        source "$candidate"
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

    # shellcheck source=/dev/null
    source "$config_file"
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
        # shellcheck source=/dev/null
        source "$cfg"
        id="${SHARE_ID:-$(basename "$cfg" .conf)}"
        printf '%s | id=%s | dsm=%s | mount=%s\n' "${SHARE_NAME:-unknown}" "$id" "${DSM_IP:-unknown}" "${MOUNT_POINT:-unknown}"
    done
    shopt -u nullglob
    ((found)) || log "No configured shares."
}

is_mounted_fast() {
    local target="$1"
    local line mount_path

    while IFS= read -r line; do
        read -r _ _ _ _ mount_path _ <<< "$line"

        # Decode mountinfo escaped characters
        mount_path="${mount_path//\\040/ }"
        mount_path="${mount_path//\\011/$'\t'}"
        mount_path="${mount_path//\\012/$'\n'}"
        mount_path="${mount_path//\\134/\\}"

        if [[ "$mount_path" == "$target" ]]; then
            return 0
        fi
    done < /proc/self/mountinfo

    return 1
}

is_smb_reachable() {
    local host="$1"

    # Probe SMB TCP port 445 with a strict timeout. Use this share's
    # configured DSM_IP; different shares may live on different servers.
    command -v timeout >/dev/null 2>&1 || return 1
    timeout 1 bash -c 'exec 3<>"/dev/tcp/$1/445"' _ "$host" >/dev/null 2>&1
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

list_shares_json() {
    local check_connectivity="${1:-0}"
    command -v python3 >/dev/null 2>&1 || { err "python3 is required for JSON output."; return 1; }
    local -a rows=()
    local cfg name reachable
    shopt -s nullglob
    for cfg in "$CONFIG_DIR"/*.conf; do
        name="$(basename "$cfg" .conf)"
        if load_share_config "$name" >/dev/null 2>&1; then
            reachable="unknown"
            if [[ "$check_connectivity" == "1" ]]; then
                if is_smb_reachable "$DSM_IP"; then reachable="true"; else reachable="false"; fi
            fi
            rows+=("$SHARE_NAME"$'\t'"$SHARE_ID"$'\t'"$DSM_IP"$'\t'"$MOUNT_POINT"$'\t'"$(is_mounted_fast "$MOUNT_POINT" && echo true || echo false)"$'\t'"$(systemctl is-enabled "$(share_service_name "$SHARE_ID")" >/dev/null 2>&1 && echo true || echo false)"$'\t'"$reachable")
        fi
    done
    printf '%s\n' "${rows[@]}" | python3 -c '
import json,sys
items=[]
for line in sys.stdin:
    line=line.rstrip("\n")
    if not line: continue
    name,share_id,host,mount,mounted,enabled,reachable=line.split("\t",6)
    items.append({
        "name":name,
        "id":share_id,
        "dsm_ip":host,
        "mount_point":mount,
        "mounted":mounted=="true",
        "service_enabled":enabled=="true",
        "nas_reachable": None if reachable=="unknown" else reachable=="true"
    })
print(json.dumps({"ok":True,"shares":items},separators=(",",":")))'
}

# ------------------------------------------------------------
# Mount and unmount
# ------------------------------------------------------------

mount_share_core() {
    local name="$1" cred_file
    install_dependencies || return 1
    load_share_config "$name" || return 1
    cred_file="$(share_credentials_path "$SHARE_ID")"
    if [[ ! -f "$cred_file" || -L "$cred_file" ]]; then
        err "Credentials missing for '$name'."
        return 1
    fi
    install -d -m 755 "$MOUNT_POINT" || {
        err "Could not create mount point '$MOUNT_POINT'."
        return 1
    }
    if mountpoint -q "$MOUNT_POINT"; then
        verify_share_mount || return 1
        log "Already mounted and verified: $MOUNT_POINT"
        return 0
    fi
    log "[mount] //$DSM_IP/$SHARE_NAME -> $MOUNT_POINT"
    if mount -t cifs "//$DSM_IP/$SHARE_NAME" "$MOUNT_POINT" -o "credentials=$cred_file,uid=0,gid=0,iocharset=utf8,vers=3.0"; then
        verify_share_mount || {
            err "Mount command succeeded, but the mounted filesystem identity could not be verified."
            return 1
        }
        log "Share '$name' mounted successfully."
        return 0
    fi
    err "Failed to mount '$name'."
    return 1
}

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

unmount_share_core() {
    local name="$1" allow_lazy="${2:-0}"
    local -a pids=()
    load_share_config "$name" || return 1
    if ! mountpoint -q "$MOUNT_POINT"; then
        log "Share '$name' is not mounted."
        return 0
    fi
    verify_share_mount || {
        err "Refusing to unmount '$MOUNT_POINT': it is not the configured SMB share."
        return 1
    }
    log "Attempting normal unmount: $MOUNT_POINT"
    if umount "$MOUNT_POINT"; then
        log "Normal unmount succeeded."
        return 0
    fi

    mapfile -t pids < <(get_mount_pids "$MOUNT_POINT")
    if ((${#pids[@]})); then
        if [[ -t 0 ]] && terminate_mount_users_interactive "${pids[@]}"; then
            if umount "$MOUNT_POINT"; then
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
            log "Lazy unmount requested."
            return 0
        fi
    fi
    err "Unmount failed; mount remains configured and no forced unmount was attempted."
    return 1
}

mount_all_shares() {
    local cfg name failed=0 found=0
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
    service="$(share_service_name "$SHARE_ID")"
    systemctl enable "$service" || return 1
    systemctl start "$service"
}

disable_systemd_service() {
    local name="$1" service
    service="$(share_service_name "$SHARE_ID")"
    # Stop first so an unmount failure is visible and does not get hidden
    # by systemctl's combined disable --now operation.
    if systemctl is-active --quiet "$service"; then
        systemctl stop "$service" || return 1
    fi
    if systemctl is-enabled "$service" >/dev/null 2>&1; then
        systemctl disable "$service" || return 1
    fi
    return 0
}

# ------------------------------------------------------------
# Add and remove
# ------------------------------------------------------------

add_share() {
    local dsm_ip="" name="" mount_point="" username="" password="" overwrite=0 password_stdin=0
    local do_mount=0 do_enable=0 do_unmount=0 do_disable=0
    local config_file cred_file tmp_config tmp_cred backup_config="" backup_cred="" old_mount_point="" definition_requested=0 existing=0 share_id="" cfg candidate_name candidate_host candidate_id

    while (($#)); do
        case "$1" in
            --dsm-ip) (($# >= 2)) || { err "--dsm-ip requires a value."; return 2; }; dsm_ip="$2"; definition_requested=1; shift 2 ;;
            --share|--name) (($# >= 2)) || { err "$1 requires a value."; return 2; }; name="$2"; shift 2 ;;
            --mount-point) (($# >= 2)) || { err "--mount-point requires a value."; return 2; }; mount_point="$2"; definition_requested=1; shift 2 ;;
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
        # shellcheck source=/dev/null
        source "$cfg"
        candidate_name="${SHARE_NAME:-}"
        candidate_host="${DSM_IP:-}"
        candidate_id="${SHARE_ID:-$(basename "$cfg" .conf)}"
        if [[ "$candidate_id" == "$name" ]]; then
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
    if [[ -n "$config_file" ]]; then
        existing=1
        # Resolve the selected config's stored ID (legacy configs use filename).
        unset SHARE_ID SHARE_NAME DSM_IP MOUNT_POINT USERNAME
        # shellcheck source=/dev/null
        source "$config_file"
        share_id="${SHARE_ID:-$(basename "$config_file" .conf)}"
        old_mount_point="${MOUNT_POINT:-}"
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
            share_id="$(new_share_id)"
        fi
        config_file="$(share_config_path "$share_id")"
        if [[ -z "$mount_point" ]]; then
            if ((existing)); then
                # Keep the current mount point unless explicitly changed.
                # shellcheck source=/dev/null
                source "$config_file"
                mount_point="$MOUNT_POINT"
            else
                mount_point="$MOUNT_BASE/${name}-${share_id}"
            fi
            if [[ -t 0 && ! $existing -eq 1 ]]; then
                prompt_value "Enter mount point" mount_point "$mount_point" || return 2
            fi
        fi
        validate_mount_point "$mount_point" || { err "Mount point must be an absolute non-root path without newlines."; return 2; }
        if ((existing)) && [[ -n "$old_mount_point" && "$mount_point" != "$old_mount_point" ]] && mountpoint -q "$old_mount_point"; then
            err "Cannot change mount point while the existing share is mounted at '$old_mount_point'. Unmount it first."
            return 1
        fi
        [[ -n "$username" ]] || prompt_value "Enter DSM username: " username || return 2
        [[ -n "$username" && "$username" != *$'\n'* && "$username" != *$'\r'* ]] || { err "Invalid username."; return 2; }

        if ((password_stdin)); then
            IFS= read -r password || { err "Could not read password from stdin."; return 2; }
        else
            prompt_secret password || return 2
        fi
        [[ -n "$password" && "$password" != *$'\n'* && "$password" != *$'\r'* ]] || { unset password; err "Password must be non-empty and cannot contain newline characters."; return 2; }

        install -d -m 755 "$mount_point" || { unset password; return 1; }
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
        } > "$tmp_config"
        {
            printf 'username=%s\n' "$username"
            printf 'password=%s\n' "$password"
        } > "$tmp_cred"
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
        rm -f -- "$backup_config" "$backup_cred"

        log "Share '$name' configured (id=$share_id)."
        create_systemd_service "$share_id" || { err "Failed to create systemd service."; return 1; }
    fi

    # Apply requested state changes using the unique share ID.
    if [[ -n "$share_id" ]]; then
        name="$share_id"
        SHARE_ID="$share_id"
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
}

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
    flock -x "$fd" || { eval "exec $fd>&-"; err "Could not acquire attachment operation lock."; return 1; }
    eval "$fd_var=$fd"
}

release_attachment_lock() {
    local fd="$1"
    flock -u "$fd" 2>/dev/null || true
    eval "exec $fd>&-"
}

validate_vmid() {
    [[ "${1:-}" =~ ^[1-9][0-9]{0,8}$ ]] || {
        err "Invalid VMID. Use a positive numeric Proxmox guest ID."
        return 1
    }
}

validate_guest_path() {
    local path="${1:-}"
    [[ "$path" == /* && "$path" != "/" && "$path" != *','* && "$path" != *$'\n'* && "$path" != *$'\r'* ]]
}

validate_subdir() {
    local path="${1:-}" part
    [[ "$path" != /* && "$path" != *','* && "$path" != *$'\n'* && "$path" != *$'\r'* ]] || return 1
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

load_attachment() {
    local id="$1" file
    [[ "$id" =~ ^[a-fA-F0-9]{32}$ ]] || { err "Invalid attachment ID."; return 2; }
    file="$(attachment_config_path "$id")"
    [[ -f "$file" && ! -L "$file" ]] || { err "Attachment '$id' is not configured."; return 1; }
    # Records are generated by this script and stored in the root-managed pmxcfs directory.
    source "$file" || return 1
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
    } > "$tmp" || ! mv -f "$tmp" "$file"; then
        rm -f "$tmp"
        err "Could not save attachment configuration."
        return 1
    fi
}

migrate_legacy_attachment_records() {
    local lock_fd cfg old_file id
    acquire_attachment_lock lock_fd || return 1
    trap 'release_attachment_lock "$lock_fd"' RETURN
    shopt -s nullglob
    for cfg in "$ATTACHMENTS_DIR"/*.conf; do
        unset ATTACHMENT_ID TYPE VMID SHARE_NAME SHARE_ID SLOT GUEST_PATH DIRID TAG HOST_PATH
        source "$cfg" || continue
        [[ -n "${ATTACHMENT_ID:-}" ]] && continue
        [[ "${TYPE:-}" =~ ^(lxc|vm)$ && "${VMID:-}" =~ ^[1-9][0-9]{0,8}$ && -n "${SHARE_ID:-}" && -n "${SLOT:-}" && -n "${HOST_PATH:-}" ]] || continue
        old_file="$cfg"
        id="$(new_attachment_id)"
        ATTACHMENT_ID="$id"
        SUBDIR=""
        ATTACHED=1
        GUEST_PATH="${GUEST_PATH:-}"
        DIRID="${DIRID:-}"
        TAG="${TAG:-}"
        save_attachment || { shopt -u nullglob; return 1; }
        rm -f -- "$old_file" || { shopt -u nullglob; err "Migrated legacy attachment '$id' but could not remove its old record '$old_file'."; return 1; }
        log "Migrated legacy attachment to ID $id."
    done
    shopt -u nullglob
}

configure_attachment() {
    local lock_fd
    acquire_attachment_lock lock_fd || return 1
    trap 'release_attachment_lock "$lock_fd"' RETURN
    local name="" vmid="" type="" subdir="" guest_path="" id="" cfg target_share_id target_share_name
    while (($#)); do
        case "$1" in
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
    if [[ "$type" == lxc ]]; then
        [[ -n "$guest_path" ]] || prompt_value "Guest mount path (absolute): " guest_path || return 2
        validate_guest_path "$guest_path" || { err "Guest path must be absolute and cannot contain commas or newlines."; return 2; }
    fi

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
        unset ATTACHMENT_ID TYPE VMID SHARE_NAME SHARE_ID SUBDIR GUEST_PATH HOST_PATH ATTACHED SLOT DIRID TAG
        source "$cfg" || continue
        if [[ "${TYPE:-}" == "$type" && "${VMID:-}" == "$vmid" && "${SHARE_ID:-}" == "$target_share_id" && "${SUBDIR:-}" == "$subdir" && "${GUEST_PATH:-}" == "$guest_path" ]]; then
            shopt -u nullglob
            err "This exact attachment definition already exists (id=${ATTACHMENT_ID:-unknown})."
            return 1
        fi
    done
    shopt -u nullglob

    id="$(new_attachment_id)"
    ATTACHMENT_ID="$id" TYPE="$type" VMID="$vmid" SHARE_NAME="$target_share_name" SHARE_ID="$target_share_id"
    SUBDIR="$subdir" GUEST_PATH="$guest_path" HOST_PATH="" ATTACHED=0 SLOT="" DIRID="" TAG=""
    save_attachment || return 1
    log "Attachment configured (id=$id). No guest mount/device has been created yet."
}

attach_configured_attachment() {
    local lock_fd
    acquire_attachment_lock lock_fd || return 1
    trap 'release_attachment_lock "$lock_fd"' RETURN
    local id="$1" guest_config="" slot="" node="" dirid="" host_path="" real_mount="" real_path="" current=""
    load_attachment "$id" || return $?
    local saved_id="$ATTACHMENT_ID" saved_type="$TYPE" saved_vmid="$VMID" saved_share_id="$SHARE_ID" saved_subdir="${SUBDIR:-}" saved_guest_path="${GUEST_PATH:-}"
    load_share_config "$saved_share_id" || return 1
    [[ "$SHARE_ID" == "$saved_share_id" ]] || { err "Configured share identity mismatch."; return 1; }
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

    if [[ "$saved_type" == lxc ]]; then
        guest_config="$(pct config "$saved_vmid" 2>/dev/null)" || { err "LXC $saved_vmid does not exist or its configuration cannot be read."; return 1; }
        if [[ "${ATTACHED:-0}" == 1 ]]; then
            current="$(grep -E "^mp${SLOT}:" <<< "$guest_config" || true)"
            [[ -n "$current" && "$current" == *"$host_path"* && "$current" == *"mp=$saved_guest_path"* ]] || { err "Attachment state says attached, but LXC slot mp${SLOT} does not match. Reconcile it manually."; return 1; }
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
        dirid="sm${saved_id:0:12}"
        if [[ "${ATTACHED:-0}" == 1 ]]; then
            current="$(grep -E "^virtiofs${SLOT}:" <<< "$guest_config" || true)"
            [[ -n "$current" && "$current" == *"dirid=$dirid"* ]] || { err "Attachment state says attached, but VM VirtIO-FS slot virtiofs${SLOT} does not match. Reconcile it manually."; return 1; }
            log "Attachment '$id' is already attached."
            return 0
        fi
        node="$(get_local_pve_node)"
        [[ -n "$node" ]] || { err "Could not determine the local Proxmox node name."; return 1; }
    fi
    slot="$(get_free_guest_slot "$saved_type" "$saved_vmid")" || return 1

    if [[ "$saved_type" == lxc ]]; then
        pct set "$saved_vmid" "--mp${slot}" "${host_path},mp=${saved_guest_path}" || { err "Failed to add LXC bind mount."; return 1; }
        TAG=""
    else
        pvesh create /cluster/mapping/dir --id "$dirid" --description "Share Manager $SHARE_NAME for VM $saved_vmid" --map "node=$node,path=$host_path" || { err "Failed to create Proxmox directory mapping '$dirid'."; return 1; }
        qm set "$saved_vmid" "--virtiofs${slot}" "dirid=${dirid},cache=auto" || {
            pvesh delete "/cluster/mapping/dir/$dirid" >/dev/null 2>&1 || true
            err "Failed to add VirtIO-FS device to VM $saved_vmid."
            return 1
        }
        TAG="$dirid"
    fi

    ATTACHMENT_ID="$saved_id" TYPE="$saved_type" VMID="$saved_vmid" SHARE_ID="$saved_share_id"
    SHARE_NAME="$SHARE_NAME" SUBDIR="$saved_subdir" GUEST_PATH="$saved_guest_path"
    HOST_PATH="$host_path" ATTACHED=1 SLOT="$slot" DIRID="$dirid" TAG="${TAG:-}"
    save_attachment || {
        if [[ "$saved_type" == lxc ]]; then pct set "$saved_vmid" --delete "mp$slot" >/dev/null 2>&1 || true
        else qm set "$saved_vmid" --delete "virtiofs$slot" >/dev/null 2>&1 || true; pvesh delete "/cluster/mapping/dir/$dirid" >/dev/null 2>&1 || true; fi
        return 1
    }
    log "Attachment '$id' attached to $saved_type guest $saved_vmid (slot=$slot, host-path=$host_path)."
    [[ "$saved_type" != vm ]] || log "Inside the VM, mount VirtIO-FS with: mount -t virtiofs $TAG /your/mount-point"
}

detach_configured_attachment() {
    local lock_fd
    acquire_attachment_lock lock_fd || return 1
    trap 'release_attachment_lock "$lock_fd"' RETURN
    local id="$1" guest_config="" current="" current_value="" saved_id saved_type saved_vmid saved_slot saved_dirid saved_host saved_guest
    load_attachment "$id" || return $?
    [[ "${ATTACHED:-0}" == 1 ]] || { log "Attachment '$id' is already detached."; return 0; }
    saved_id="$ATTACHMENT_ID"; saved_type="$TYPE"; saved_vmid="$VMID"; saved_slot="$SLOT"; saved_dirid="${DIRID:-}"; saved_host="$HOST_PATH"; saved_guest="${GUEST_PATH:-}"
    [[ "$saved_slot" =~ ^[0-9]+$ && -n "$saved_host" ]] || { err "Attachment state is invalid; refusing to modify guest configuration."; return 1; }

    if [[ "$saved_type" == lxc ]]; then
        guest_config="$(pct config "$saved_vmid" 2>/dev/null)" || { err "Could not read LXC $saved_vmid configuration."; return 1; }
        current="$(grep -E "^mp${saved_slot}:" <<< "$guest_config" || true)"
        [[ -n "$current" ]] || { err "LXC mount slot mp$saved_slot is absent; refusing an unverified detach."; return 1; }
        current_value="${current#*: }"
        [[ ",$current_value," == *",$saved_host,"* && ",$current_value," == *",mp=$saved_guest,"* ]] || { err "LXC mount slot mp$saved_slot no longer matches this attachment."; return 1; }
        pct set "$saved_vmid" --delete "mp$saved_slot" || { err "Failed to remove LXC mount slot mp$saved_slot."; return 1; }
    else
        guest_config="$(qm config "$saved_vmid" 2>/dev/null)" || { err "Could not read VM $saved_vmid configuration."; return 1; }
        current="$(grep -E "^virtiofs${saved_slot}:" <<< "$guest_config" || true)"
        if [[ -n "$current" ]]; then
            [[ "$current" == *"dirid=$saved_dirid"* ]] || { err "VM VirtIO-FS slot virtiofs$saved_slot no longer matches this attachment."; return 1; }
            qm set "$saved_vmid" --delete "virtiofs$saved_slot" || { err "Failed to remove VM VirtIO-FS slot virtiofs$saved_slot."; return 1; }
        else
            log "VM VirtIO-FS device is already absent; reconciling attachment state and mapping."
        fi
        if [[ -n "$saved_dirid" ]]; then
            pvesh delete "/cluster/mapping/dir/$saved_dirid" || {
                err "VirtIO-FS device is absent, but directory mapping '$saved_dirid' could not be removed. Retry detach after fixing the mapping."
                return 1
            }
        fi
    fi
    ATTACHMENT_ID="$saved_id" TYPE="$saved_type" VMID="$saved_vmid" SLOT="" DIRID="" TAG="" HOST_PATH="" ATTACHED=0
    save_attachment || { err "Guest device was detached, but attachment state could not be saved. Reconcile the record manually."; return 1; }
    log "Attachment '$id' detached from $saved_type guest $saved_vmid. Configuration retained."
}

create_attachment_service() {
    local id="$1" service_file tmp_service share_id
    load_attachment "$id" || return 1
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

enable_attachment_startup() {
    local id="$1" service
    create_attachment_service "$id" || return 1
    service="$(attachment_service_name "$id")"
    systemctl enable "$service" || return 1
    systemctl restart "$service"
}

disable_attachment_startup() {
    local id="$1" service
    load_attachment "$id" || return 1
    service="$(attachment_service_name "$id")"
    if systemctl is-active --quiet "$service"; then
        systemctl stop "$service" || return 1
    elif [[ "${ATTACHED:-0}" == 1 ]]; then
        detach_configured_attachment "$id" || return 1
    fi
    if systemctl is-enabled "$service" >/dev/null 2>&1; then
        systemctl disable "$service" || return 1
    fi
    log "Startup disabled for attachment '$id'."
}

remove_configured_attachment() {
    local id="$1" service
    load_attachment "$id" || return 1
    service="$(attachment_service_name "$id")"
    disable_attachment_startup "$id" || return 1
    load_attachment "$id" || return 1
    [[ "${ATTACHED:-0}" == 1 ]] && detach_configured_attachment "$id" || true
    rm -f -- "$(attachment_config_path "$id")" "$SYSTEMD_DIR/$service" || return 1
    systemctl daemon-reload || return 1
    log "Attachment '$id' configuration removed."
}

list_attachments() {
    local cfg ATTACHMENT_ID TYPE VMID SHARE_NAME SHARE_ID SUBDIR GUEST_PATH HOST_PATH ATTACHED SLOT DIRID TAG found=0
    shopt -s nullglob
    for cfg in "$ATTACHMENTS_DIR"/*.conf; do
        [[ -f "$cfg" && ! -L "$cfg" ]] || continue
        unset ATTACHMENT_ID TYPE VMID SHARE_NAME SHARE_ID SUBDIR GUEST_PATH HOST_PATH ATTACHED SLOT DIRID TAG
        source "$cfg" || continue
        found=1
        printf '%s | %s %s | share=%s | subdir=/%s | guest-path=%s | attached=%s | startup=%s' \
            "${ATTACHMENT_ID:-legacy}" "${TYPE:-?}" "${VMID:-?}" "${SHARE_NAME:-?}" "${SUBDIR:-}" "${GUEST_PATH:-N/A}" \
            "$([[ "${ATTACHED:-0}" == 1 ]] && echo yes || echo no)" \
            "$(systemctl is-enabled "$(attachment_service_name "${ATTACHMENT_ID:-legacy}")" >/dev/null 2>&1 && echo enabled || echo disabled)"
        [[ "${ATTACHED:-0}" != 1 ]] || printf ' | slot=%s' "${SLOT:-?}"
        printf '\n'
    done
    shopt -u nullglob
    ((found)) || log "No configured guest attachments."
}

remove_share() {
    local name="" yes=0 lazy=0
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
    name="$SHARE_NAME"

    local attachment attached_share_id attached_id
    shopt -s nullglob
    for attachment in "$ATTACHMENTS_DIR"/*.conf; do
        unset SHARE_ID ATTACHMENT_ID
        source "$attachment" || continue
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
    if mountpoint -q "$MOUNT_POINT"; then
        unmount_share_core "$share_id" "$lazy" || {
            err "Removal aborted: unmount failed. Configuration and credentials retained."
            return 1
        }
    fi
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
}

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
  --share NAME_OR_UUID  Existing configured share
  --vmid ID             Proxmox guest ID
  --type lxc|vm         Guest type
  --subdir PATH         Relative directory inside the share; '.' means share root
  --guest-path PATH     Required for LXC; absolute path inside the container

Shares/add options:
  --name NAME         Share name or UUID (alias: --share)
  --dsm-ip HOST       DSM IP address or hostname
  --mount-point PATH  Local mount point (default: $MOUNT_BASE/NAME-UUID)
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
  --check-connectivity  With list --json, test each share server on TCP port 445 (1s timeout)
USAGE
}

dispatch() {
    local command="${1:-}" name="" lazy=0
    shift || true
    case "$command" in
        add|shares) add_share "$@" ;;
        attachment|configure-attachment) configure_attachment "$@" ;;
        attach) (($# == 1)) || { err "Usage: $SCRIPT_PATH attach ATTACHMENT_ID"; return 2; }; attach_configured_attachment "$1" ;;
        detach) (($# == 1)) || { err "Usage: $SCRIPT_PATH detach ATTACHMENT_ID"; return 2; }; detach_configured_attachment "$1" ;;
        enable-attachment) (($# == 1)) || { err "Usage: $SCRIPT_PATH enable-attachment ATTACHMENT_ID"; return 2; }; enable_attachment_startup "$1" ;;
        disable-attachment) (($# == 1)) || { err "Usage: $SCRIPT_PATH disable-attachment ATTACHMENT_ID"; return 2; }; disable_attachment_startup "$1" ;;
        remove-attachment) (($# == 1)) || { err "Usage: $SCRIPT_PATH remove-attachment ATTACHMENT_ID"; return 2; }; remove_configured_attachment "$1" ;;
        attachments) list_attachments ;;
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
                list_shares_json "$check_connectivity"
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

    require_root || return 1
    initialize_directories || return 1
    migrate_legacy_attachment_records || return 1

    if ((JSON_MODE)); then
        command -v python3 >/dev/null 2>&1 || { err "python3 is required for --json."; return 1; }
        tmp="$(mktemp)" || return 1
        dispatch "${args[@]}" >"$tmp" 2>&1
        status=$?
        python3 - "$status" "$tmp" <<'PY'
import json,sys
status=int(sys.argv[1])
with open(sys.argv[2], encoding="utf-8", errors="replace") as f:
    output=f.read()
response={"ok": status == 0, "exit_code": status, "output": output}
try:
    payload=json.loads(output)
    if isinstance(payload, dict) and "shares" in payload:
        response.pop("output", None)
        response["shares"]=payload["shares"]
except (json.JSONDecodeError, TypeError):
    pass
print(json.dumps(response, separators=(",", ":")))
PY
        rm -f "$tmp"
        return "$status"
    fi

    dispatch "${args[@]}"
}

main "$@"
