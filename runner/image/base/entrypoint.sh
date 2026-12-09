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

# Export standard credential paths into runner job environment
if [ -d /home/runner/.oci ]; then
  echo "OCI_CONFIG_FILE=/home/runner/.oci/config" >> /home/runner/actions-runner/.env 2>/dev/null || true
elif [ -d /home/oci/.oci ]; then
  [ -e /home/runner/.oci ] || ln -s /home/oci/.oci /home/runner/.oci 2>/dev/null || true
  echo "OCI_CONFIG_FILE=/home/oci/.oci/config" >> /home/runner/actions-runner/.env 2>/dev/null || true
fi
if [ -d /home/runner/.kube ]; then
  echo "KUBECONFIG=/home/runner/.kube/config" >> /home/runner/actions-runner/.env 2>/dev/null || true
elif [ -d /home/oci/.kube ]; then
  [ -e /home/runner/.kube ] || ln -s /home/oci/.kube /home/runner/.kube 2>/dev/null || true
  echo "KUBECONFIG=/home/oci/.kube/config" >> /home/runner/actions-runner/.env 2>/dev/null || true
fi
if [ -d /home/runner/.aws ]; then
  echo "AWS_CONFIG_FILE=/home/runner/.aws/config" >> /home/runner/actions-runner/.env 2>/dev/null || true
  echo "AWS_SHARED_CREDENTIALS_FILE=/home/runner/.aws/credentials" >> /home/runner/actions-runner/.env 2>/dev/null || true
fi
if [ -d /home/runner/.docker ] && { [ ! -w /home/runner/.docker ] || { [ -d /home/runner/.docker/buildx/activity ] && [ ! -w /home/runner/.docker/buildx/activity ]; }; }; then
  mkdir -p /tmp/.docker-runner
  if [ -r /home/runner/.docker/config.json ]; then
    cp /home/runner/.docker/config.json /tmp/.docker-runner/config.json 2>/dev/null || true
  fi
  echo "DOCKER_CONFIG=/tmp/.docker-runner" >> /home/runner/actions-runner/.env 2>/dev/null || true
fi

exec ./run.sh --jitconfig "$JIT_CONFIG"
