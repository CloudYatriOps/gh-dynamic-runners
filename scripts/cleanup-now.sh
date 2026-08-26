#!/usr/bin/env bash
set -euo pipefail
docker ps -aq --filter label=winfo.dynamic-runner=true --filter status=exited | xargs -r docker rm
