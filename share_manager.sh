#!/bin/bash
# ========================================================
# Portable DSM SMB3 Share Manager with Auto-Installer & Secure Keyring
# ========================================================

CONFIG_DIR="$HOME/.dsm_shares"
SYSTEMD_DIR="$HOME/.config/systemd/user"
mkdir -p "$CONFIG_DIR" "$SYSTEMD_DIR"

# Absolute path to this script (for systemd ExecStart)
SCRIPT_PATH="$(readlink -f "$0")"

# ---------------- Auto-Installer ----------------
install_dependencies() {
    echo "Checking required packages..."
    DEPS=(cifs-utils libsecret-tools)
    MISSING=()
    for pkg in "${DEPS[@]}"; do
        if ! command -v "$pkg" >/dev/null 2>&1; then
            MISSING+=("$pkg")
        fi
    done

    if [ ${#MISSING[@]} -gt 0 ]; then
        echo "Installing missing packages: ${MISSING[*]}"
        if command -v apt >/dev/null 2>&1; then
            sudo apt update && sudo apt install -y "${MISSING[@]}"
        elif command -v pacman >/dev/null 2>&1; then
            sudo pacman -S --needed "${MISSING[@]}"
        elif command -v dnf >/dev/null 2>&1; then
            sudo dnf install -y "${MISSING[@]}"
        else
            echo "Unsupported package manager. Please install: ${MISSING[*]}"
            exit 1
        fi
    fi
    echo "All dependencies installed."
}

# ---------------- FUNCTIONS ----------------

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

    cat <<EOF > "$CONFIG_FILE"
DSM_IP=$DSM_IP
SHARE_NAME=$SHARE_NAME
MOUNT_POINT=$MOUNT_POINT
USERNAME=$USERNAME
EOF

    chmod 600 "$CONFIG_FILE"

    # Store password securely in keyring
    secret-tool store --label="DSM SMB3 share $SHARE_NAME" dsm-ip "$DSM_IP" share "$SHARE_NAME" username "$USERNAME" <<<"$PASSWORD"

    echo "Share '$SHARE_NAME' added."

    # --- Create systemd service ---
    SERVICE_FILE="$SYSTEMD_DIR/mount_dsm_$SHARE_NAME.service"
    cat <<EOF > "$SERVICE_FILE"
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
EOF

    systemctl --user daemon-reload
    systemctl --user enable "mount_dsm_$SHARE_NAME.service"
    systemctl --user start "mount_dsm_$SHARE_NAME.service"

    echo "Auto-mount enabled for '$SHARE_NAME'."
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
        # Remove password from keyring
        secret-tool clear dsm-ip "$DSM_IP" share "$SHARE_NAME" username "$USERNAME"
        sudo umount "$MOUNT_POINT" 2>/dev/null
        rm -f "$CONFIG_FILE"
        echo "Share '$SHARE_NAME' removed."
        if [[ -f "$SERVICE_FILE" ]]; then
            systemctl --user disable "mount_dsm_$SHARE_NAME.service"
            rm -f "$SERVICE_FILE"
            systemctl --user daemon-reload
        fi
    else
        echo "Share '$SHARE_NAME' not found."
    fi
}

mount_share() {
    SHARE_NAME="$1"
    if [[ -z "$SHARE_NAME" ]]; then
        echo "Configured shares:"
        ls "$CONFIG_DIR"
        read -p "Enter share name to mount: " SHARE_NAME
        SHARE_NAME="$(echo "$SHARE_NAME" | xargs)"
    fi

    CONFIG_FILE="$CONFIG_DIR/$SHARE_NAME.conf"
    if [[ -f "$CONFIG_FILE" ]]; then
        # shellcheck source=/dev/null
        source "$CONFIG_FILE"
        MOUNT_POINT=${MOUNT_POINT:-"$HOME/mnt/$SHARE_NAME"}
        mkdir -p "$MOUNT_POINT"

        # Retrieve password from keyring
        PASSWORD=$(secret-tool lookup dsm-ip "$DSM_IP" share "$SHARE_NAME" username "$USERNAME")
        if [ -z "$PASSWORD" ]; then
            echo "Password not found in keyring. Run 'Add share' again."
            return
        fi

        CRED_FILE=$(mktemp)
        chmod 600 "$CRED_FILE"
        cat <<EOF > "$CRED_FILE"
username=$USERNAME
password=$PASSWORD
EOF

        sudo mount -t cifs "//$DSM_IP/$SHARE_NAME" "$MOUNT_POINT" \
            -o credentials="$CRED_FILE",uid="$(id -u)",gid="$(id -g)",iocharset=utf8,vers=3.0
        rm -f "$CRED_FILE"

        echo "Share '$SHARE_NAME' mounted at $MOUNT_POINT"
    else
        echo "Share '$SHARE_NAME' not found."
    fi
}

unmount_share() {
    echo "Configured shares:"
    ls "$CONFIG_DIR"
    read -p "Enter share name to unmount: " SHARE_NAME
    SHARE_NAME="$(echo "$SHARE_NAME" | xargs)"

    CONFIG_FILE="$CONFIG_DIR/$SHARE_NAME.conf"
    if [[ -f "$CONFIG_FILE" ]]; then
        # shellcheck source=/dev/null
        source "$CONFIG_FILE"
        sudo umount "$MOUNT_POINT"
        echo "Share '$SHARE_NAME' unmounted."
    else
        echo "Share '$SHARE_NAME' not found."
    fi
}

list_shares() {
    echo "Configured shares:"
    ls "$CONFIG_DIR"
}

# ---------------- MAIN ----------------
install_dependencies

# Called from systemd: share_manager.sh mount <SHARE_NAME>
if [[ "$1" == "mount" && -n "$2" ]]; then
    mount_share "$2"
    exit 0
fi

while true; do
    echo "=============================="
    echo " DSM SMB3 Share Manager (Secure)"
    echo "=============================="
    echo "1) Add share"
    echo "2) Remove share"
    echo "3) Mount share"
    echo "4) Unmount share"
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
