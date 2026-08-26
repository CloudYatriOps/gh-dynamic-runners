#!/usr/bin/env bash
set -euo pipefail
need(){ command -v "$1" >/dev/null || { echo "Missing: $1"; exit 1; }; }
for cmd in docker curl jq openssl; do need "$cmd"; done
docker info >/dev/null
test -d /home/oci || { echo 'Missing /home/oci'; exit 1; }
test -S /var/run/docker.sock || { echo 'Missing Docker socket'; exit 1; }
echo 'Preflight passed'
