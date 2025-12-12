#!/bin/bash
# ========================================================
# Portable DSM SMB3 Share Manager with Auto-Installer & Secure Keyring
# ========================================================

CONFIG_DIR="$HOME/.dsm_shares"
SYSTEMD_DIR="$HOME/.config/systemd/user"
mkdir -p "$CONFIG_DIR" "$SYSTEMD_DIR"

# Absolute path to this script (for systemd ExecStart)
SCRIPT_PATH="$(readlink -f "$0")"

# Flag: 0 = normal sudo, 1 = use sudo -A (askpass)
USE_ASKPASS=0

# ---------------- Auto-Installer ----------------
install_dependencies() {
    echo "Checking required packages..."
    # We check for commands, then map to package names
    DEPS_CMDS=(mount.cifs secret-tool fuser)
    MISSING_PKGS=()

    for cmd in "${DEPS_CMDS[@]}"; do
        found=0

        # First try normal PATH lookup
        if command -v "$cmd" >/dev/null 2>&1; then
            found=1
        else
            # Also look in common sbin locations (for mount.cifs, fuser, etc.)
            if [ -x "/sbin/$cmd" ] || [ -x "/usr/sbin/$cmd" ]; then
                found=1
            fi
        fi

        if [ "$found" -eq 0 ]; then
            case "$cmd" in
                mount.cifs)   MISSING_PKGS+=("cifs-utils") ;;
                secret-tool)  MISSING_PKGS+=("libsecret-tools") ;;
                fuser)        MISSING_PKGS+=("psmisc") ;;
            esac
        fi
    done

    if [ ${#MISSING_PKGS[@]} -gt 0 ]; then
        echo "Installing missing packages: ${MISSING_PKGS[*]}"
        if command -v apt >/dev/null 2>&1; then
            sudo apt update && sudo apt install -y "${MISSING_PKGS[@]}"
        elif command -v pacman >/dev/null 2>&1; then
            sudo pacman -S --needed "${MISSING_PKGS[@]}"
        elif command -v dnf >/dev/null 2>&1; then
            sudo dnf install -y "${MISSING_PKGS[@]}"
        else
            echo "Unsupported package manager. Please install: ${MISSING_PKGS[*]}"
            exit 1
        fi
    fi
    echo "All dependencies installed."
}

# ---------------- Sudo helper ----------------

run_sudo() {
    # usage: run_sudo <cmd> [args...]
    if [[ "$USE_ASKPASS" -eq 1 ]]; then
        sudo -A "$@"
    else
        sudo "$@"
    fi
}

# ---------------- Helpers for PID handling ----------------

# Collect user-owned PIDs that currently use a mountpoint
get_mount_pids() {
    local MP="$1"
    # No sudo here: as non-root, fuser will only list our own processes
    fuser -m "$MP" 2>/dev/null \
        | tr ' ' '\n' \
        | grep -E '^[0-9]+$' \
        | sort -u
}

# Kill a cached list of PIDs (that had handles before umount)
kill_mount_users() {
    # $@ = list of PIDs that had handles on the share before umount
    local PIDS=("$@")

    if [ ${#PIDS[@]} -eq 0 ]; then
        echo "No cached PIDs to kill."
        return 0
    fi

    # Filter to PIDs that are still running
    local ALIVE=()
    for pid in "${PIDS[@]}"; do
        if kill -0 "$pid" 2>/dev/null; then
            ALIVE+=("$pid")
        fi
    done

    if [ ${#ALIVE[@]} -eq 0 ]; then
        echo "Cached PIDs are no longer running. Nothing to kill."
        return 0
    fi

    echo "Processes (still alive) that used the share before unmount: ${ALIVE[*]}"
    echo "Sending SIGTERM..."
    kill -TERM "${ALIVE[@]}" 2>/dev/null || true
    sleep 2

    # Check again after TERM
    local STILL_ALIVE=()
    for pid in "${ALIVE[@]}"; do
        if kill -0 "$pid" 2>/dev/null; then
            STILL_ALIVE+=("$pid")
        fi
    done

    if [ ${#STILL_ALIVE[@]} -gt 0 ]; then
        echo "Processes still alive after SIGTERM, sending SIGKILL: ${STILL_ALIVE[*]}"
        kill -KILL "${STILL_ALIVE[@]}" 2>/dev/null || true
        sleep 1
    else
        echo "All processes exited after SIGTERM."
    fi
}

# ---------------- Core CIFS helpers (no prompts) ----------------

mount_share_core() {
    local SHARE_NAME="$1"
    local CONFIG_FILE="$CONFIG_DIR/$SHARE_NAME.conf"

    if [[ ! -f "$CONFIG_FILE" ]]; then
        echo "Share '$SHARE_NAME' not found (config $CONFIG_FILE missing)."
        return 1
    fi

    # shellcheck source=/dev/null
    source "$CONFIG_FILE"
    local MOUNT_POINT="${MOUNT_POINT:-"$HOME/mnt/$SHARE_NAME"}"
    mkdir -p "$MOUNT_POINT"

    # Retrieve password from keyring
    local PASSWORD
    PASSWORD=$(secret-tool lookup dsm-ip "$DSM_IP" share "$SHARE_NAME" username "$USERNAME")
    if [ -z "$PASSWORD" ]; then
        echo "Password not found in keyring for '$SHARE_NAME'. Run 'Add share' again."
        return 1
    fi

    local CRED_FILE
    CRED_FILE=$(mktemp)
    chmod 600 "$CRED_FILE"
    cat <<EOF_CRED > "$CRED_FILE"
username=$USERNAME
password=$PASSWORD
EOF_CRED

    echo "[mount] //$DSM_IP/$SHARE_NAME -> $MOUNT_POINT"

    if run_sudo mount -t cifs "//$DSM_IP/$SHARE_NAME" "$MOUNT_POINT" \
        -o credentials="$CRED_FILE",uid="$(id -u)",gid="$(id -g)",iocharset=utf8,vers=3.0; then
        echo "Share '$SHARE_NAME' mounted at $MOUNT_POINT."
        rm -f "$CRED_FILE"
        return 0
    else
        echo "Failed to mount '$SHARE_NAME' at $MOUNT_POINT."
        rm -f "$CRED_FILE"
        return 1
    fi
}

unmount_share_core() {
    local SHARE_NAME="$1"
    local CONFIG_FILE="$CONFIG_DIR/$SHARE_NAME.conf"

    if [[ ! -f "$CONFIG_FILE" ]]; then
        echo "Share '$SHARE_NAME' not found (config $CONFIG_FILE missing)."
        return 1
    fi

    # shellcheck source=/dev/null
    source "$CONFIG_FILE"
    local MOUNT_POINT="${MOUNT_POINT:-"$HOME/mnt/$SHARE_NAME"}"

    # Is it actually a mountpoint?
    if ! mountpoint -q "$MOUNT_POINT"; then
        echo "Share '$SHARE_NAME' is not mounted at $MOUNT_POINT. Nothing to unmount."
        return 0
    fi

    # 1) Get the real processes using the share BEFORE unmount (user-owned only)
    echo "Collecting processes using $MOUNT_POINT before unmount..."
    mapfile -t PRE_PIDS < <(get_mount_pids "$MOUNT_POINT")
    echo "Cached PIDs: ${PRE_PIDS[*]:-"<none>"}"

    # 2) Attempt unmount
    echo "Attempting normal unmount of '$SHARE_NAME' from $MOUNT_POINT..."
    local success=0

    if run_sudo umount "$MOUNT_POINT" 2>/dev/null; then
        echo "Normal unmount succeeded."
        success=1
    else
        echo "Normal unmount failed. Doing lazy unmount (umount -l)..."
        run_sudo umount -l "$MOUNT_POINT" 2>/dev/null && echo "Lazy unmount requested."
        echo "Immediately doing forced+lazy unmount (umount -lf)..."
        run_sudo umount -lf "$MOUNT_POINT" 2>/dev/null && echo "Forced+lazy unmount requested."
        success=1
    fi

    # 3) Kill only the processes that had handles BEFORE unmount and are still alive
    if [ ${#PRE_PIDS[@]} -gt 0 ]; then
        echo "Cleaning up processes that had handles on $MOUNT_POINT before unmount..."
        kill_mount_users "${PRE_PIDS[@]}"
    else
        echo "No cached PIDs to clean up after unmount."
    fi

    # 4) Final safety: if still a mountpoint, try once more
    if mountpoint -q "$MOUNT_POINT"; then
        echo "Mountpoint still active after cleanup, trying final umount -lf..."
        run_sudo umount -lf "$MOUNT_POINT" 2>/dev/null && echo "Final forced unmount requested."
    fi

    if [ "$success" -eq 0 ]; then
        echo "Warning: unmount of '$SHARE_NAME' may not have completed cleanly."
    fi

    return 0
}

# ---------------- High-level FUNCTIONS ----------------

add_share() {
    read -p "Enter DSM IP or hostname: " DSM_IP
    read -p "Enter share name: " SHARE_NAME
    # Trim spaces around share name
    SHARE_NAME="$(echo "$SHARE_NAME" | xargs)"

    read -p "Enter mount point (full path, e.g., $HOME/mnt/$SHARE_NAME): " MOUNT_POINT
    MOUNT_POINT=${MOUNT_POINT:-"$HOME/mnt/$SHARE_NAME"}
    read -p "Enter DSM username: " USERNAME
    read -s -p "Enter DSM password: " PASSWORD
    echo

    mkdir -p "$MOUNT_POINT"

    CONFIG_FILE="$CONFIG_DIR/$SHARE_NAME.conf"

    cat <<EOF_CONF > "$CONFIG_FILE"
DSM_IP=$DSM_IP
SHARE_NAME=$SHARE_NAME
MOUNT_POINT=$MOUNT_POINT
USERNAME=$USERNAME
EOF_CONF

    chmod 600 "$CONFIG_FILE"

    # Store password securely in keyring
    secret-tool store --label="DSM SMB3 share $SHARE_NAME" dsm-ip "$DSM_IP" share "$SHARE_NAME" username "$USERNAME" <<<"$PASSWORD"

    echo "Share '$SHARE_NAME' added."

    # --- Create systemd service (user unit) with dynamic script path ---
    SERVICE_FILE="$SYSTEMD_DIR/mount_dsm_$SHARE_NAME.service"
    cat <<EOF_SVC > "$SERVICE_FILE"
[Unit]
Description=Mount DSM share $SHARE_NAME
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=$SCRIPT_PATH mount $SHARE_NAME
RemainAfterExit=yes

[Install]
WantedBy=default.target
EOF_SVC

    systemctl --user daemon-reload
    systemctl --user enable "mount_dsm_$SHARE_NAME.service"
    systemctl --user start "mount_dsm_$SHARE_NAME.service"

    echo "Auto-mount enabled for '$SHARE_NAME' (systemd --user, using $SCRIPT_PATH)."
}

remove_share() {
    echo "Configured shares:"
    ls "$CONFIG_DIR"
    read -p "Enter share name to remove: " SHARE_NAME
    SHARE_NAME="$(echo "$SHARE_NAME" | xargs)"

    CONFIG_FILE="$CONFIG_DIR/$SHARE_NAME.conf"
    SERVICE_FILE="$SYSTEMD_DIR/mount_dsm_$SHARE_NAME.service"

    if [[ -f "$CONFIG_FILE" ]]; then
        # shellcheck source=/dev/null
        source "$CONFIG_FILE"
        local MP="${MOUNT_POINT:-"$HOME/mnt/$SHARE_NAME"}"

        # Stop systemd user service if it exists
        if systemctl --user list-unit-files | grep -q "mount_dsm_$SHARE_NAME.service"; then
            systemctl --user stop "mount_dsm_$SHARE_NAME.service" 2>/dev/null || true
            systemctl --user disable "mount_dsm_$SHARE_NAME.service" 2>/dev/null || true
        fi

        # Remove password from keyring
        secret-tool clear dsm-ip "$DSM_IP" share "$SHARE_NAME" username "$USERNAME"

        # Try to unmount cleanly
        if mountpoint -q "$MP"; then
            unmount_share_core "$SHARE_NAME"
        fi

        rm -f "$CONFIG_FILE"
        echo "Share '$SHARE_NAME' removed from configuration."

        if [[ -f "$SERVICE_FILE" ]]; then
            rm -f "$SERVICE_FILE"
            systemctl --user daemon-reload
        fi
    else
        echo "Share '$SHARE_NAME' not found."
    fi
}

# Interactive mount (uses sudo, per-share)
mount_share() {
    local SHARE_NAME="$1"
    if [[ -z "$SHARE_NAME" ]]; then
        echo "Configured shares:"
        ls "$CONFIG_DIR"
        read -p "Enter share name to mount: " SHARE_NAME
        SHARE_NAME="$(echo "$SHARE_NAME" | xargs)"
    fi

    mount_share_core "$SHARE_NAME"
}

# Systemd / non-interactive mount: one share
mount_share_systemd() {
    local SHARE_NAME="$1"
    mount_share_core "$SHARE_NAME"
}

# Systemd / non-interactive mount: all shares
mount_all_shares() {
    echo "Mounting all configured shares for user $USER..."
    shopt -s nullglob
    local cfg
    local any=0

    for cfg in "$CONFIG_DIR"/*.conf; do
        [[ -f "$cfg" ]] || continue
        any=1
        local SHARE_NAME
        SHARE_NAME="$(basename "$cfg" .conf)"
        echo "----"
        mount_share_systemd "$SHARE_NAME"
    done

    if [ "$any" -eq 0 ]; then
        echo "No shares found in $CONFIG_DIR."
    fi
}

unmount_share() {
    echo "Configured shares:"
    ls "$CONFIG_DIR"
    read -p "Enter share name to unmount: " SHARE_NAME
    SHARE_NAME="$(echo "$SHARE_NAME" | xargs)"

    unmount_share_core "$SHARE_NAME"
}

list_shares() {
    echo "Configured shares:"
    ls "$CONFIG_DIR"
}

# ---------------- MAIN ----------------

# 1) Systemd / non-interactive mode:
#    - share_manager.sh mount           -> mount all shares
#    - share_manager.sh mount <SHARE>   -> mount one share
if [[ "$1" == "mount" ]]; then
    # Service mode → enable askpass if available
    USE_ASKPASS=1
    if [ -z "$SUDO_ASKPASS" ]; then
        if command -v ssh-askpass >/dev/null 2>&1; then
            export SUDO_ASKPASS="$(command -v ssh-askpass)"
        else
            echo "Warning: SUDO_ASKPASS is not set and 'ssh-askpass' not found."
            echo "sudo may still fail under systemd if it cannot prompt for a password."
        fi
    fi

    if [[ -n "$2" ]]; then
        mount_share_systemd "$2"
    else
        mount_all_shares
    fi
    exit 0
fi

# 2) Interactive mode: menu-based, with auto-install and sudo as needed
install_dependencies

while true; do
    echo "=============================="
    echo " DSM SMB3 Share Manager (Secure)"
    echo "=============================="
    echo "1) Add share"
    echo "2) Remove share"
    echo "3) Mount share (interactive, uses sudo)"
    echo "4) Unmount share (interactive, cached-PID killer)"
    echo "5) List shares"
    echo "6) Exit"
    read -p "Choose an option [1-6]: " OPTION
    case $OPTION in
        1) add_share ;;
        2) remove_share ;;
        3) mount_share ;;
        4) unmount_share ;;
        5) list_shares ;;
        6) exit 0 ;;
        *) echo "Invalid option" ;;
    esac
done
