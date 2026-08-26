#!/usr/bin/env bash
set -euo pipefail
docker build -t winfo-gh-runner-platform:latest runner-images/platform
docker build -t winfo-gh-runner-security:latest runner-images/security
docker compose build
