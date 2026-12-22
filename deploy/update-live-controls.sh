#!/usr/bin/env bash
# Standalone in-place update of the live controls, local worker and guarded broker.
set -Eeuo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
exec bash deploy/update-attachment-placement.sh "$@"
