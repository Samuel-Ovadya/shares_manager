#!/usr/bin/env bash
# Uninstall does not unmount anything or delete the local ownership record.
set -Eeuo pipefail
[[ $EUID == 0 ]] || exit 1
read -rp 'Disable and uninstall the agent (preserves mounts and state)? Type REMOVE: ' answer
[[ $answer == REMOVE ]] || exit 1
systemctl disable --now pveshare-guest-agent.timer
systemctl stop pveshare-guest-agent.service
rm -f /etc/systemd/system/pveshare-guest-agent.{service,timer} /usr/local/sbin/pveshare-guest-agent /etc/pveshare-guest-agent/token /etc/pveshare-guest-agent/config.json
systemctl daemon-reload
echo 'Agent removed. Revoke its token in the WebApp. Existing mounts and ownership history retained.'
