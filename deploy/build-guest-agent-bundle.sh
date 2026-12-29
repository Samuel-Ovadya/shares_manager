#!/usr/bin/env bash
# Package only the reviewed, checksum-verified guest installer payload.
set -Eeuo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
[[ $# == 1 && $1 == /* ]] || { echo 'Usage: build-guest-agent-bundle.sh ABSOLUTE_OUTPUT' >&2; exit 2; }
# Deterministic metadata keeps the bundle digest stable across deployments.
tar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner --mode=0644 --dereference \
    -czf "$1" -C guest-agent install.sh agent.py pveshare-guest-agent.service pveshare-guest-agent.timer uninstall.sh
