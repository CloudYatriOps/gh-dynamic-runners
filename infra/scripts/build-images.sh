#!/usr/bin/env bash
# Run from the repository root (this is what Makefile and the deploy workflow do).
set -euo pipefail
docker build -t winfo-gh-runner-platform:latest runner/image/platform
docker build -t winfo-gh-runner-security:latest runner/image/security
docker compose -f infra/docker/docker-compose.yml build
