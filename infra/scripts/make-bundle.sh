#!/usr/bin/env bash
set -euo pipefail
dest="${1:?usage: make-bundle.sh <destination-directory>}"
mkdir -p "$dest/frontend" "$dest/infra/scripts"
cp infra/docker/docker-compose.yml infra/docker/docker-compose.existing-host.yml infra/docker/Caddyfile infra/docker/Caddyfile.external "$dest/"
cp config/runners.example.yml "$dest/runners.template.yml"
cp -R frontend/src "$dest/frontend/src"
cp infra/scripts/remote-deploy.sh infra/scripts/existing-host-deploy.sh "$dest/infra/scripts/"
