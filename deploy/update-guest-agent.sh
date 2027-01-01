#!/usr/bin/env bash
# Explicitly enable the new guest-only listener on an existing standalone WebApp.
set -Eeuo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
[[ $EUID == 0 && $# == 2 && $1 =~ ^[1-9][0-9]{2,8}$ ]] || {
  echo 'Usage: bash deploy/update-guest-agent.sh CTID https://agent.example.internal' >&2; exit 2;
}
echo 'This legacy updater is superseded by the paired fresh installer and coordinated security update.' >&2
echo 'Use deploy/README.md; the new installer enables guest-agent and node enrollment together.' >&2
exit 2
