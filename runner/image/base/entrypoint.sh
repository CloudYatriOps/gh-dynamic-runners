#!/usr/bin/env bash
# Register as an ephemeral runner, execute exactly one job, deregister.
set -euo pipefail
: "${GITHUB_URL:?required}" "${RUNNER_TOKEN:?required}" "${RUNNER_NAME:?required}" "${RUNNER_GROUP:?required}"

cd /home/runner/actions-runner

# --ephemeral means GitHub retires the registration after one job, so a failed
# deregistration cannot leave a runner claiming to be available.
cleanup() { ./config.sh remove --token "$RUNNER_TOKEN" >/dev/null 2>&1 || true; }
trap cleanup EXIT INT TERM

./config.sh \
  --url "$GITHUB_URL" \
  --token "$RUNNER_TOKEN" \
  --name "$RUNNER_NAME" \
  --runnergroup "$RUNNER_GROUP" \
  --labels "${RUNNER_LABELS:-}" \
  --work "${RUNNER_WORKDIR:-_work}" \
  --ephemeral \
  --unattended \
  --disableupdate

exec ./run.sh
