#!/usr/bin/env bash
# Compatibility entry point: attachment placement changes require a worker update.
set -Eeuo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
exec bash deploy/update-attachment-placement.sh "$@"
