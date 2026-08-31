#!/usr/bin/env bash
# JIT-configured runner. JIT_CONFIG is self-contained - it already carries the
# runner's name, its GitHub runner group, its labels, and its one-time
# credentials - so nothing else needs to be passed in, and there is no
# separate config.sh registration step. GitHub enforces ephemeral behaviour
# for JIT runners itself: this process exits after exactly one job.
#
# Deregistration on early exit is intentionally NOT attempted here - JIT
# runners cannot deregister themselves (no separate token to do it with).
# A runner that never completes normally is cleaned up by the controller's
# reconciliation pass (app.runners.reconcile_offline_runners), which deletes
# offline registrations that have no matching container.
set -euo pipefail
: "${JIT_CONFIG:?required}"

cd /home/runner/actions-runner

# Inject short-lived GH_TOKEN / GITHUB_TOKEN into runner .env so steps access gh headlessly
if [ -n "${GH_TOKEN:-}" ]; then
  echo "GH_TOKEN=${GH_TOKEN}" >> /home/runner/actions-runner/.env
  echo "GITHUB_TOKEN=${GH_TOKEN}" >> /home/runner/actions-runner/.env
fi

exec ./run.sh --jitconfig "$JIT_CONFIG"
