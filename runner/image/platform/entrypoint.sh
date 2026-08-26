#!/usr/bin/env bash
set -euo pipefail
: "${GITHUB_URL:?required}" "${RUNNER_TOKEN:?required}" "${RUNNER_GROUP:?required}" "${RUNNER_NAME:?required}"
cd /home/runner/actions-runner
cleanup(){ ./config.sh remove --token "$RUNNER_TOKEN" || true; }
trap cleanup EXIT
./config.sh --url "$GITHUB_URL" --token "$RUNNER_TOKEN" --name "$RUNNER_NAME" --runnergroup "$RUNNER_GROUP" --labels "$RUNNER_LABELS" --ephemeral --unattended --disableupdate --work "${RUNNER_WORKDIR:-_work}"
./run.sh
