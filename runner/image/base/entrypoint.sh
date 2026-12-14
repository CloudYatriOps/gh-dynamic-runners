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

# Materialize locked-down host credentials (mounted at /run/host-creds/<name>)
# into their target paths owned by runner:runner with strict 0700/0600 permissions,
# without altering permissions on the host VM.
if [ -n "${HOST_CRED_MIRRORS:-}" ]; then
  IFS=';' read -ra _mirrors <<< "${HOST_CRED_MIRRORS}"
  for _pair in "${_mirrors[@]}"; do
    _cname="${_pair%%=*}"
    _ctarget="${_pair#*=}"
    _csrc="/run/host-creds/${_cname}"
    if [ -n "$_cname" ] && [ -n "$_ctarget" ] && sudo test -e "$_csrc"; then
      sudo mkdir -p "$(dirname "$_ctarget")"
      _p="$(dirname "$_ctarget")"
      while [ "$_p" != "/" ] && [ "$_p" != "/home" ] && [ "$_p" != "/home/runner" ]; do
        sudo chmod a+rx "$_p" 2>/dev/null || true
        _p="$(dirname "$_p")"
      done
      if sudo test -d "$_csrc"; then
        sudo rm -rf "$_ctarget" 2>/dev/null || true
        sudo cp -rL "$_csrc" "$_ctarget" || sudo cp -r "$_csrc" "$_ctarget"
        sudo chown -R runner:runner "$_ctarget"
        sudo find "$_ctarget" -type d -exec chmod 700 {} +
        sudo find "$_ctarget" -type f -exec chmod 600 {} +
      else
        sudo cp -L "$_csrc" "$_ctarget"
        sudo chown runner:runner "$_ctarget"
        sudo chmod 600 "$_ctarget"
      fi
    fi
  done
fi

# Export standard credential paths into runner job environment
if [ -d /home/runner/.oci ]; then
  echo "OCI_CONFIG_FILE=/home/runner/.oci/config" >> /home/runner/actions-runner/.env 2>/dev/null || true
elif [ -n "${OCI_CONFIG_FILE:-}" ] && [ -d "$(dirname "${OCI_CONFIG_FILE}")" ]; then
  [ -e /home/runner/.oci ] || ln -s "$(dirname "${OCI_CONFIG_FILE}")" /home/runner/.oci 2>/dev/null || true
fi
echo "OCI_CLI_SUPPRESS_FILE_PERMISSIONS_WARNING=True" >> /home/runner/actions-runner/.env 2>/dev/null || true
if [ -d /home/runner/.kube ]; then
  echo "KUBECONFIG=/home/runner/.kube/config" >> /home/runner/actions-runner/.env 2>/dev/null || true
fi
if [ -d /home/runner/.aws ]; then
  echo "AWS_CONFIG_FILE=/home/runner/.aws/config" >> /home/runner/actions-runner/.env 2>/dev/null || true
  echo "AWS_SHARED_CREDENTIALS_FILE=/home/runner/.aws/credentials" >> /home/runner/actions-runner/.env 2>/dev/null || true
fi
if [ -d /home/runner/.docker ] && [ -z "${DOCKER_CONFIG:-}" ]; then
  mkdir -p /tmp/.docker-runner
  if [ -r /home/runner/.docker/config.json ]; then
    cp /home/runner/.docker/config.json /tmp/.docker-runner/config.json 2>/dev/null || true
  fi
  echo "DOCKER_CONFIG=/tmp/.docker-runner" >> /home/runner/actions-runner/.env 2>/dev/null || true
fi

# Allow containerized workflow steps (Trivy, Gitleaks, Semgrep, etc. running as
# arbitrary UIDs via docker run -v $PWD:/workspace) to write reports into _work
# without modifying workflow files or weakening ~/.ssh / ~/.oci permissions.
sudo mkdir -p /home/runner/actions-runner/_work
sudo chown runner:runner /home/runner/actions-runner/_work 2>/dev/null || true
chmod 0777 /home/runner/actions-runner/_work 2>/dev/null || true
setfacl -m o::rwx,m::rwx /home/runner/actions-runner/_work 2>/dev/null || true
setfacl -d -m o::rwx,m::rwx /home/runner/actions-runner/_work 2>/dev/null || true

./run.sh --jitconfig "$JIT_CONFIG" &
_runner_pid=$!
trap 'kill -TERM "$_runner_pid" 2>/dev/null || true' TERM INT
wait "$_runner_pid"
_rc=$?
sudo rm -rf /home/runner/actions-runner/_work/* /home/runner/actions-runner/_work/.[!.]* 2>/dev/null || true
exit "$_rc"
