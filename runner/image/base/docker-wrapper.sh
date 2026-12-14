#!/usr/bin/env bash
# Translates container-local _work paths in docker run/create bind mounts
# to RUNNER_HOST_WORK_DIR so sibling containers launched via /var/run/docker.sock
# (e.g. Trivy, Gitleaks, Semgrep with -v "$(pwd):/workspace") see the real
# checked-out workspace instead of an empty root-owned host directory.
set -euo pipefail

REAL_DOCKER="/usr/bin/docker"
CONTAINER_WORK="/home/runner/actions-runner/_work"

if [ -z "${RUNNER_HOST_WORK_DIR:-}" ] || [ $# -eq 0 ]; then
  exec "$REAL_DOCKER" "$@"
fi

subcmd=""
for arg in "$@"; do
  case "$arg" in
    -*) ;;
    *) subcmd="$arg"; break ;;
  esac
done

if [ "$subcmd" != "run" ] && [ "$subcmd" != "create" ]; then
  exec "$REAL_DOCKER" "$@"
fi

rewrite_vol_spec() {
  local spec="$1"
  local src="${spec%%:*}"
  if [[ "$src" == "$CONTAINER_WORK"* ]]; then
    local rest="${spec#"$src"}"
    local new_src="${RUNNER_HOST_WORK_DIR}${src#"$CONTAINER_WORK"}"
    printf '%s%s' "$new_src" "$rest"
  else
    printf '%s' "$spec"
  fi
}

rewrite_mount_spec() {
  local spec="$1"
  spec="${spec//source=${CONTAINER_WORK}/source=${RUNNER_HOST_WORK_DIR}}"
  spec="${spec//src=${CONTAINER_WORK}/src=${RUNNER_HOST_WORK_DIR}}"
  printf '%s' "$spec"
}

args=()
expect=""
for arg in "$@"; do
  if [ "$expect" = "vol" ]; then
    args+=("$(rewrite_vol_spec "$arg")")
    expect=""
    continue
  elif [ "$expect" = "mount" ]; then
    args+=("$(rewrite_mount_spec "$arg")")
    expect=""
    continue
  fi

  case "$arg" in
    -v|--volume)
      args+=("$arg")
      expect="vol"
      ;;
    --volume=*)
      args+=("--volume=$(rewrite_vol_spec "${arg#--volume=}")")
      ;;
    -v*)
      args+=("-v$(rewrite_vol_spec "${arg#-v}")")
      ;;
    --mount)
      args+=("$arg")
      expect="mount"
      ;;
    --mount=*)
      args+=("--mount=$(rewrite_mount_spec "${arg#--mount=}")")
      ;;
    *)
      args+=("$arg")
      ;;
  esac
done

exec "$REAL_DOCKER" "${args[@]}"
