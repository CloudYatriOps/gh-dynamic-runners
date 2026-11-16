#!/usr/bin/env bash
set -euo pipefail

ROOT="${1:?usage: existing-host-deploy.sh <deployment-directory>}"
cd "$ROOT"

fail() { echo "ERROR: $*" >&2; exit 1; }
note() { echo "==> $*"; }

[ "$(id -u)" -eq 0 ] || fail "run as root"
[ -f .deploy.env ] || fail ".deploy.env is missing"

DOCKER_CONFIG="$(mktemp -d)"
export DOCKER_CONFIG
cleanup() { rm -rf "$DOCKER_CONFIG" .deploy.env; }
trap cleanup EXIT

set -a
. ./.deploy.env
set +a

for name in CONTROLLER_IMAGE RUNNER_IMAGE SOURCE_SHA BUILD_RUN_ID GHCR_USER GHCR_TOKEN ADOPT_ENV_FILE ADOPT_APP_KEY ADOPT_ROOT ADOPT_NETWORK ADOPT_DB_CONTAINER PROXY_HTTP_PORT; do
  [ -n "${!name:-}" ] || fail "required value $name is empty"
done
LOCAL_IMAGES="${DEPLOY_LOCAL_IMAGES:-0}"
digest_ref='^ghcr\.io/[a-z0-9._/-]+@sha256:[0-9a-f]{64}$'
if [ "$LOCAL_IMAGES" != "1" ]; then
  [[ "$CONTROLLER_IMAGE" =~ $digest_ref ]] || fail "CONTROLLER_IMAGE is not a digest-pinned ghcr.io reference"
  [[ "$RUNNER_IMAGE" =~ $digest_ref ]] || fail "RUNNER_IMAGE is not a digest-pinned ghcr.io reference"
fi
[[ "$PROXY_HTTP_PORT" =~ ^[0-9]{2,5}$ ]] || fail "PROXY_HTTP_PORT must be numeric"
[[ "$ADOPT_NETWORK" =~ ^[A-Za-z0-9_.-]+$ ]] || fail "ADOPT_NETWORK is not a valid network name"
[ -f "$ADOPT_ENV_FILE" ] || fail "the existing environment file $ADOPT_ENV_FILE was not found"
[ -f "$ADOPT_APP_KEY" ] || fail "the existing GitHub App key $ADOPT_APP_KEY was not found"
[ -f "$ADOPT_ROOT/config/runners.yml" ] || fail "the existing runner configuration $ADOPT_ROOT/config/runners.yml was not found"
openssl pkey -noout -in "$ADOPT_APP_KEY" 2>/dev/null || fail "$ADOPT_APP_KEY is not a valid PEM private key"

OLD_CONTROLLER=gh-dynamic-runners-controller
OLD_FRONTEND=gh-dynamic-runners-frontend
NEW_PROXY=gh-dynamic-runners-proxy
PROJECT=(docker compose -p gh-dynamic-runners --project-directory "$ROOT" -f docker-compose.yml -f docker-compose.existing-host.yml)

docker info >/dev/null 2>&1 || fail "the Docker daemon is not running"
docker compose version >/dev/null 2>&1 || fail "the Docker Compose plugin is missing"
[ -n "$(docker ps -q --filter "name=^${ADOPT_DB_CONTAINER}\$")" ] || fail "the existing database container $ADOPT_DB_CONTAINER is not running"
docker inspect "$ADOPT_DB_CONTAINER" --format '{{json .NetworkSettings.Networks}}' | grep -q "\"$ADOPT_NETWORK\"" || fail "$ADOPT_DB_CONTAINER is not attached to network $ADOPT_NETWORK"

pick() { grep -m1 -E "^$1=" "$ADOPT_ENV_FILE" || true; }
for required in DATABASE_PASSWORD GITHUB_ORG GITHUB_ORG_URL GITHUB_APP_ID GITHUB_APP_INSTALLATION_ID ADMIN_API_TOKEN HOST_HOME; do
  [ -n "$(pick "$required")" ] || fail "$required is missing from $ADOPT_ENV_FILE"
done
db_name="$(pick DATABASE_NAME | cut -d= -f2-)"; db_name="${db_name:-runners}"
db_user="$(pick DATABASE_USER | cut -d= -f2-)"; db_user="${db_user:-runners}"

note "Preparing directories and the encryption key"
mkdir -p secrets config backups state
chmod 711 secrets
chmod 700 backups state
if [ ! -f state/secrets.env ]; then
  (umask 077; echo "APP_MASTER_KEY=$(openssl rand -base64 32)" > state/secrets.env)
fi
chmod 600 state/secrets.env
set -a
. ./state/secrets.env
set +a

if [ "$LOCAL_IMAGES" = "1" ]; then
  note "Using images already present on this host (DEPLOY_LOCAL_IMAGES=1)"
  docker image inspect "$CONTROLLER_IMAGE" >/dev/null 2>&1 || fail "$CONTROLLER_IMAGE is not present locally"
else
  note "Pulling the exact images named by the Build manifest"
  printf '%s' "$GHCR_TOKEN" | docker login ghcr.io -u "$GHCR_USER" --password-stdin >/dev/null
  docker pull -q "$CONTROLLER_IMAGE" >/dev/null
  if [ "${PULL_RUNNER_IMAGE:-0}" = "1" ]; then docker pull -q "$RUNNER_IMAGE" >/dev/null; fi
  docker logout ghcr.io >/dev/null 2>&1 || true
  unset GHCR_TOKEN
  [[ "$(docker image inspect "$CONTROLLER_IMAGE" --format '{{join .RepoDigests " "}}')" == *"${CONTROLLER_IMAGE#*@}"* ]] || fail "$CONTROLLER_IMAGE was pulled but the local digest does not match"
fi
[ "$(docker run --rm --entrypoint id "$CONTROLLER_IMAGE" -u)" != "0" ] || fail "the controller image runs as root"
docker pull -q caddy:2.8-alpine >/dev/null 2>&1 || docker image inspect caddy:2.8-alpine >/dev/null 2>&1 || fail "caddy:2.8-alpine is neither pullable nor present"

note "Backing up the database before any change"
backup="backups/pre-${SOURCE_SHA:0:12}-$(date -u +%Y%m%dT%H%M%SZ).dump"
(umask 077; docker exec "$ADOPT_DB_CONTAINER" pg_dump -U "$db_user" -Fc "$db_name" > "$backup")
[ -s "$backup" ] || fail "the database backup is empty; nothing was changed"
note "Backup written to $ROOT/$backup"

note "Carrying over the existing configuration"
install -m 400 -o 10001 -g 10001 "$ADOPT_APP_KEY" secrets/github-app.pem
if [ -f "$ADOPT_ROOT/infra/docker/secrets/kubeconfig" ]; then
  install -m 644 -o 10001 -g 10001 "$ADOPT_ROOT/infra/docker/secrets/kubeconfig" secrets/kubeconfig
fi
install -m 644 "$ADOPT_ROOT/config/runners.yml" config/runners.yml
LOGS="$ADOPT_ROOT/infra/docker/logs"
[ -d "$LOGS" ] || { mkdir -p logs; chown 10001:10001 logs; LOGS="$ROOT/logs"; }
(umask 077
 {
   for key in GITHUB_ORG GITHUB_ORG_URL GITHUB_API_URL GITHUB_APP_ID GITHUB_APP_INSTALLATION_ID DATABASE_NAME DATABASE_USER DATABASE_PASSWORD ADMIN_API_TOKEN HOST_HOME RUNNER_STALE_SECONDS RUNNER_START_TIMEOUT_SECONDS CLEANUP_INTERVAL_SECONDS LOG_LEVEL K8S_ENABLED RELEASE_APP RELEASE_SOURCE_REPO RELEASE_DEPLOY_REPO RELEASE_ENVIRONMENTS K8S_NAMESPACE KUBECONFIG GH_TOKEN SMTP_HOST SMTP_PORT SMTP_USERNAME SMTP_PASSWORD SMTP_FROM SMTP_USE_TLS ARGOCD_ENABLED ARGOCD_API_URL ARGOCD_TOKEN KARGO_ENABLED KARGO_API_URL KARGO_TOKEN; do
     line="$(pick "$key")"
     [ -z "$line" ] || echo "$line"
   done
   echo "CONTROLLER_IMAGE=$CONTROLLER_IMAGE"
   echo "RUNNER_IMAGE=$RUNNER_IMAGE"
   echo "GITHUB_APP_PRIVATE_KEY_PATH=/run/secrets/github-app.pem"
   echo "APP_MASTER_KEY=$APP_MASTER_KEY"
   echo "DOCKER_SOCK_GID=$(stat -c '%g' /var/run/docker.sock)"
   echo "CONTROLLER_VERSION=${SOURCE_SHA:0:12}"
   echo "CONTROLLER_GIT_SHA=$SOURCE_SHA"
   echo "FORCE_SECURE_COOKIES=1"
   echo "TRUSTED_PROXY_HOPS=${TRUSTED_PROXY_HOPS:-2}"
   echo "PROXY_HTTP_PORT=$PROXY_HTTP_PORT"
   echo "CADDYFILE=Caddyfile.external"
   echo "ADOPT_NETWORK=$ADOPT_NETWORK"
   echo "LOG_MOUNT=$LOGS"
   echo "DEPLOY_LOCAL_IMAGES=$LOCAL_IMAGES"
 } > .env)
chmod 600 .env
"${PROJECT[@]}" config -q || fail "the Compose files did not validate"

SWAPPED=()
swap_out() {
  local suffix="previous-$(date -u +%Y%m%d%H%M%S)" name
  for name in "$OLD_CONTROLLER" "$OLD_FRONTEND"; do
    [ -n "$(docker ps -aq --filter "name=^${name}\$")" ] || continue
    [ "$(docker inspect "$name" --format '{{index .Config.Labels "com.docker.compose.project"}}')" != "gh-dynamic-runners" ] || continue
    docker update --restart=no "$name" >/dev/null
    docker stop "$name" >/dev/null
    docker rename "$name" "${name}-${suffix}"
    SWAPPED+=("$name:${name}-${suffix}")
    note "Stopped and renamed $name to ${name}-${suffix} (kept, not removed)"
  done
}
swap_back() {
  local pair original renamed
  "${PROJECT[@]}" rm -fs controller caddy >/dev/null 2>&1 || true
  for pair in "${SWAPPED[@]}"; do
    original="${pair%%:*}"; renamed="${pair#*:}"
    docker rename "$renamed" "$original" >/dev/null 2>&1 || true
    docker update --restart=unless-stopped "$original" >/dev/null 2>&1 || true
    docker start "$original" >/dev/null 2>&1 || true
    note "Restored $original"
  done
}
rollback_and_fail() {
  "${PROJECT[@]}" logs --tail 80 controller 2>&1 | sed -E 's/(password|token|secret|key)=[^ ]+/\1=<redacted>/Ig' >&2 || true
  if [ "${#SWAPPED[@]}" -gt 0 ]; then
    note "Rolling back: the previous controller and frontend are being restored"
    swap_back
  elif [ -f state/last-good.env ]; then
    note "Rolling back: restarting the last version that reported healthy"
    . ./state/last-good.env
    sed -i "s|^CONTROLLER_IMAGE=.*|CONTROLLER_IMAGE=$LAST_GOOD_CONTROLLER_IMAGE|" .env
    DEPLOY_LOCAL_IMAGES=1 "${PROJECT[@]}" up -d --pull never --no-deps controller caddy >/dev/null 2>&1 || true
  fi
  fail "$1; the previous version is running again and the database backup is $ROOT/$backup"
}

note "Replacing only the GHA controller and frontend containers"
swap_out
if [ -z "$(docker ps -q --filter "name=^${NEW_PROXY}\$")" ] && [ -n "$(ss -ltnH "sport = :$PROXY_HTTP_PORT")" ]; then
  rollback_and_fail "port $PROXY_HTTP_PORT is still in use after stopping the previous frontend"
fi

note "Starting the new controller and proxy (migrations run on start; the database container is not touched)"
DEPLOY_LOCAL_IMAGES="$LOCAL_IMAGES" "${PROJECT[@]}" up -d --pull never --no-deps controller caddy || rollback_and_fail "the new containers could not be started"

ok=0
for _ in $(seq 1 "${DEPLOY_HEALTH_ATTEMPTS:-60}"); do
  if "${PROJECT[@]}" exec -T controller python -c "import json,os,sys,urllib.request; d=json.load(urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=4)); db=d.get('database',{}); local=os.environ.get('DEPLOY_LOCAL_IMAGES')=='1'; sys.exit(0 if d.get('status')=='ok' or (local and db.get('connected') and db.get('migrated') and d.get('docker',{}).get('available')) else 1)" >/dev/null 2>&1; then ok=1; break; fi
  sleep 3
done
[ "$ok" -eq 1 ] || rollback_and_fail "the new controller did not report healthy"

printf 'LAST_GOOD_CONTROLLER_IMAGE=%s\n' "$CONTROLLER_IMAGE" > state/last-good.env
printf '{"deployed_at":"%s","source_sha":"%s","build_run_id":"%s","controller_image":"%s","runner_image":"%s","previous":"%s"}\n' \
  "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$SOURCE_SHA" "$BUILD_RUN_ID" "$CONTROLLER_IMAGE" "$RUNNER_IMAGE" "${SWAPPED[*]:-none}" >> state/deployments.log
note "Deployment recorded in $ROOT/state/deployments.log"
