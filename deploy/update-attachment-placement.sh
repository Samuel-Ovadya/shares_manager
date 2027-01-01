#!/usr/bin/env bash
# Standalone in-place update of the guest inventory, attachment placement and guarded worker.
set -Eeuo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
[[ $EUID == 0 && $# == 1 && $1 =~ ^[1-9][0-9]{2,8}$ ]] || {
  echo 'Usage: bash deploy/update-attachment-placement.sh CTID' >&2; exit 2;
}
ct=$1
# The identity-aware runtime requires the coordinated cutover and adoption.
echo 'This updater is superseded by deploy/update-guest-identity.sh CTID on paired installations.' >&2
echo 'Use the secure deployment procedure in deploy/README.md.' >&2
exit 2
