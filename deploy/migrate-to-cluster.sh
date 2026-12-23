#!/usr/bin/env bash
# Two-phase, in-place conversion of the original standalone installation.
set -Eeuo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
[[ $EUID == 0 && -t 0 ]] || { echo 'Run interactively as root on Proxmox.' >&2; exit 1; }
sha256sum -c deploy/SHA256SUMS
exec /usr/bin/python3 -E -s -B deploy/migrate-to-cluster.py "$@"
