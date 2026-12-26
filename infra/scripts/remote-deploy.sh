#!/usr/bin/env bash
set -euo pipefail

ROOT="${1:?usage: remote-deploy.sh <deployment-directory>}"
cd "$ROOT"

fail() { echo "ERROR: $*" >&2; exit 1; }
note() { echo "==> $*"; }

[ "$(id -u)" -eq 0 ] || fail "run as root (the Deploy workflow uses sudo)"
[ -f .deploy.env ] || fail ".deploy.env is missing; it is written by the Deploy workflow"

DOCKER_CONFIG="$(mktemp -d)"
export DOCKER_CONFIG
cleanup() { rm -rf "$DOCKER_CONFIG" .deploy.env .app-key.pem; }
trap cleanup EXIT

set -a
. ./.deploy.env
set +a

for name in CONTROLLER_IMAGE RUNNER_IMAGE SOURCE_SHA BUILD_RUN_ID APP_DOMAIN ACME_EMAIL GITHUB_OWNER GH_APP_ID GH_APP_INSTALLATION_ID RUNNER_GROUP INITIAL_ADMIN_PASSWORD GHCR_USER GHCR_TOKEN; do
  [ -n "${!name:-}" ] || fail "required value $name is empty"
done
[ -f .app-key.pem ] || fail "the GitHub App private key was not delivered"

LOCAL_IMAGES="${DEPLOY_LOCAL_IMAGES:-0}"
digest_ref='^ghcr\.io/[a-z0-9._/-]+@sha256:[0-9a-f]{64}$'
if [ "$LOCAL_IMAGES" != "1" ]; then
  [[ "$CONTROLLER_IMAGE" =~ $digest_ref ]] || fail "CONTROLLER_IMAGE is not a digest-pinned ghcr.io reference"
  [[ "$RUNNER_IMAGE" =~ $digest_ref ]] || fail "RUNNER_IMAGE is not a digest-pinned ghcr.io reference"
fi
[[ "$APP_DOMAIN" =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$ ]] || fail "APP_DOMAIN must be a lowercase DNS name such as runners.example.com"
[[ "$ACME_EMAIL" =~ ^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$ ]] || fail "ACME_EMAIL is not an email address"
[[ "$RUNNER_GROUP" =~ ^[A-Za-z0-9._\ -]+$ ]] || fail "RUNNER_GROUP contains unsupported characters"
[[ "$GH_APP_ID" =~ ^[0-9]+$ ]] || fail "GH_APP_ID must be numeric"
[[ "$GH_APP_INSTALLATION_ID" =~ ^[0-9]+$ ]] || fail "GH_APP_INSTALLATION_ID must be numeric"
[ "${#INITIAL_ADMIN_PASSWORD}" -ge 12 ] || fail "INITIAL_ADMIN_PASSWORD must be at least 12 characters"
case "$INITIAL_ADMIN_PASSWORD" in *"'"*|*$'
'*) fail "INITIAL_ADMIN_PASSWORD must not contain a single quote or a line break" ;; esac
openssl pkey -noout -in .app-key.pem 2>/dev/null || fail "the GitHub App private key is not a valid PEM private key"

note "Checking the host against the supported-host contract"
if [ -r /etc/os-release ]; then
  . /etc/os-release
fi
OS_ID="${ID:-unknown}"
OS_VERSION_ID="${VERSION_ID:-unknown}"
OS_CODENAME="${VERSION_CODENAME:-}"
[ "$(uname -m)" = "x86_64" ] || fail "unsupported CPU architecture '$(uname -m)'; supported: x86_64 (amd64)"
if [ "$LOCAL_IMAGES" != "1" ] && [ -r /proc/meminfo ]; then
  mem_kb="$(awk '/MemTotal/ {print $2}' /proc/meminfo)"
  [ "$mem_kb" -ge 3500000 ] || fail "at least 4 GB of RAM is required (found $((mem_kb / 1024)) MB)"
fi
free_kb="$(df -Pk "$ROOT" | awk 'NR==2 {print $4}')"
[ "$LOCAL_IMAGES" = "1" ] || [ "$free_kb" -ge 15000000 ] || fail "at least 15 GB of free disk is required under $ROOT (found $((free_kb / 1024)) MB)"

if ! command -v docker >/dev/null 2>&1; then
  case "$OS_ID" in
    ubuntu)
      [ "$LOCAL_IMAGES" = "1" ] || case "$OS_VERSION_ID" in 22.04|24.04) ;; *) fail "Docker is not installed and auto-install supports Ubuntu 22.04/24.04 (found ${OS_ID} ${OS_VERSION_ID}). Install Docker Engine + Compose v2 first." ;; esac
      note "Installing Docker Engine from Docker's official Ubuntu apt repository"
      export DEBIAN_FRONTEND=noninteractive
      apt-get update -qq
      apt-get install -y -qq ca-certificates curl gnupg openssl
      install -m 0755 -d /etc/apt/keyrings
      curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
      chmod a+r /etc/apt/keyrings/docker.asc
      echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${OS_CODENAME} stable" > /etc/apt/sources.list.d/docker.list
      apt-get update -qq
      apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-compose-plugin
      ;;
    debian)
      note "Installing Docker Engine from Docker's official Debian apt repository"
      export DEBIAN_FRONTEND=noninteractive
      apt-get update -qq
      apt-get install -y -qq ca-certificates curl gnupg openssl
      install -m 0755 -d /etc/apt/keyrings
      curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
      chmod a+r /etc/apt/keyrings/docker.asc
      echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian ${OS_CODENAME} stable" > /etc/apt/sources.list.d/docker.list
      apt-get update -qq
      apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-compose-plugin
      ;;
    ol|rhel|centos|rocky|almalinux)
      note "Installing Docker Engine via dnf/yum for ${OS_ID}"
      pkg_mgr="dnf"; command -v dnf >/dev/null 2>&1 || pkg_mgr="yum"
      "$pkg_mgr" install -y -q yum-utils curl openssl || "$pkg_mgr" install -y -q dnf-plugins-core curl openssl
      if command -v yum-config-manager >/dev/null 2>&1; then
        yum-config-manager --add-repo https://download.docker.com/linux/centos/docker-ce.repo
      else
        dnf config-manager --add-repo https://download.docker.com/linux/centos/docker-ce.repo
      fi
      "$pkg_mgr" install -y -q docker-ce docker-ce-cli containerd.io docker-compose-plugin
      ;;
    fedora)
      note "Installing Docker Engine via dnf for Fedora"
      dnf install -y -q dnf-plugins-core curl openssl
      dnf config-manager addrepo --from-repofile=https://download.docker.com/linux/fedora/docker-ce.repo || dnf config-manager --add-repo https://download.docker.com/linux/fedora/docker-ce.repo
      dnf install -y -q docker-ce docker-ce-cli containerd.io docker-compose-plugin
      ;;
    *)
      fail "Docker is not installed and auto-install is not available for '${OS_ID}' (${OS_VERSION_ID}). Install Docker Engine and the Compose v2 plugin, then re-run Deploy."
      ;;
  esac
else
  note "Docker is already installed on ${OS_ID} (${OS_VERSION_ID}); skipping OS-specific installation"
fi
if command -v systemctl >/dev/null 2>&1; then
  systemctl enable --now docker >/dev/null 2>&1 || true
fi
docker info >/dev/null 2>&1 || fail "the Docker daemon is not running"
docker compose version >/dev/null 2>&1 || fail "the Docker Compose plugin is missing; install docker-compose-plugin from Docker's repository"

port_in_use() {
  local p="$1"
  if command -v ss >/dev/null 2>&1; then
    [ -n "$(ss -ltnH "sport = :$p")" ]
  elif command -v python3 >/dev/null 2>&1; then
    ! python3 -c "import socket,sys; s=socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(('0.0.0.0', int(sys.argv[1]))); s.close()" "$p" >/dev/null 2>&1
  else
    return 1
  fi
}

proxy_running="$(docker ps --filter name=^gh-dynamic-runners-proxy$ --format '{{.Names}}')"
if [ -z "$proxy_running" ]; then
  for port in ${DEPLOY_PROXY_PORTS:-80 443}; do
    if port_in_use "$port"; then
      fail "port $port is already in use by another service; Caddy needs ports 80 and 443 for automatic TLS"
    fi
  done
fi

note "Preparing directories and persistent secrets"
mkdir -p secrets config host-home caddy-data caddy-config backups state
chmod 711 secrets
chmod 700 backups state
chown 10002:10002 caddy-data caddy-config
if [ ! -f state/secrets.env ]; then
  (umask 077
   {
     echo "DATABASE_PASSWORD=$(openssl rand -hex 24)"
     echo "ADMIN_API_TOKEN=$(openssl rand -hex 32)"
     echo "APP_MASTER_KEY=$(openssl rand -base64 32)"
   } > state/secrets.env)
fi
chmod 600 state/secrets.env
install -m 400 -o 10001 -g 10001 .app-key.pem secrets/github-app.pem
set -a
. ./state/secrets.env
set +a

if [ "$LOCAL_IMAGES" = "1" ]; then
  note "Using images already present on this host (DEPLOY_LOCAL_IMAGES=1)"
  docker image inspect "$CONTROLLER_IMAGE" >/dev/null 2>&1 || fail "$CONTROLLER_IMAGE is not present locally"
  docker image inspect "$RUNNER_IMAGE" >/dev/null 2>&1 || fail "$RUNNER_IMAGE is not present locally"
else
  note "Pulling the exact images named by the Build manifest"
  printf '%s' "$GHCR_TOKEN" | docker login ghcr.io -u "$GHCR_USER" --password-stdin >/dev/null
  docker pull -q "$CONTROLLER_IMAGE" >/dev/null
  docker pull -q "$RUNNER_IMAGE" >/dev/null
  docker logout ghcr.io >/dev/null 2>&1 || true
  unset GHCR_TOKEN
  for image in "$CONTROLLER_IMAGE" "$RUNNER_IMAGE"; do
    [[ "$(docker image inspect "$image" --format '{{join .RepoDigests " "}}')" == *"${image#*@}"* ]] || fail "$image was pulled but the local digest does not match"
  done
fi
[ "$(docker run --rm --entrypoint id "$CONTROLLER_IMAGE" -u)" != "0" ] || fail "the controller image runs as root"
[ "$(docker run --rm --entrypoint id "$RUNNER_IMAGE" -u)" != "0" ] || fail "the runner image runs as root"

if [ -n "$(docker ps -q --filter name='^gh-dynamic-runners-postgres$')" ]; then
  note "Backing up the database before applying this version"
  backup="backups/pre-${SOURCE_SHA:0:12}-$(date -u +%Y%m%dT%H%M%SZ).dump"
  (umask 077; docker exec gh-dynamic-runners-postgres pg_dump -U "${DATABASE_USER:-runners}" -Fc "${DATABASE_NAME:-runners}" > "$backup")
  [ -s "$backup" ] || fail "the database backup is empty; the deployment is stopped before any change"
  ls -1t backups/pre-*.dump 2>/dev/null | tail -n +11 | while read -r old; do rm -f "$old"; done
fi

note "Writing configuration"
docker_sock_gid="$(stat -c '%g' /var/run/docker.sock 2>/dev/null || stat -f '%g' /var/run/docker.sock 2>/dev/null || python3 -c 'import os; print(os.stat("/var/run/docker.sock").st_gid)')"
sed -e "s|\${RUNNER_IMAGE}|${RUNNER_IMAGE}|g" -e "s|\${RUNNER_GROUP}|${RUNNER_GROUP}|g" runners.template.yml > config/runners.yml
chmod 644 config/runners.yml
(umask 077
 {
   echo "CONTROLLER_IMAGE=$CONTROLLER_IMAGE"
   echo "RUNNER_IMAGE=$RUNNER_IMAGE"
   echo "RUNNER_GROUP=$RUNNER_GROUP"
   echo "GITHUB_ORG=$GITHUB_OWNER"
   echo "GITHUB_ORG_URL=https://github.com/$GITHUB_OWNER"
   echo "GITHUB_APP_ID=$GH_APP_ID"
   echo "GITHUB_APP_INSTALLATION_ID=$GH_APP_INSTALLATION_ID"
   echo "GITHUB_APP_PRIVATE_KEY_PATH=/run/secrets/github-app.pem"
   echo "APP_DOMAIN=$APP_DOMAIN"
   echo "ACME_EMAIL=$ACME_EMAIL"
   echo "DATABASE_PASSWORD=$DATABASE_PASSWORD"
   echo "ADMIN_API_TOKEN=$ADMIN_API_TOKEN"
   echo "APP_MASTER_KEY=$APP_MASTER_KEY"
   echo "INITIAL_ADMIN_PASSWORD='$INITIAL_ADMIN_PASSWORD'"
   echo "INITIAL_ADMIN_EMAIL=$ACME_EMAIL"
   echo "HOST_HOME=$ROOT/host-home"
   echo "DOCKER_SOCK_GID=$docker_sock_gid"
   echo "CONTROLLER_VERSION=${SOURCE_SHA:0:12}"
   echo "CONTROLLER_GIT_SHA=$SOURCE_SHA"
 } > .env)
chmod 600 .env

docker compose --project-directory "$ROOT" -f docker-compose.yml config -q || fail "docker-compose.yml did not validate"

note "Pulling the pinned PostgreSQL and Caddy images"
docker compose --project-directory "$ROOT" -f docker-compose.yml pull -q postgres caddy || fail "could not pull the PostgreSQL and Caddy images from their registry"

note "Starting PostgreSQL"
docker compose --project-directory "$ROOT" -f docker-compose.yml up -d --pull never postgres
for _ in $(seq 1 40); do
  state="$(docker inspect --format '{{.State.Health.Status}}' gh-dynamic-runners-postgres 2>/dev/null || echo starting)"
  [ "$state" = "healthy" ] && break
  sleep 3
done
[ "$state" = "healthy" ] || fail "PostgreSQL did not become healthy"

note "Starting the controller and proxy (migrations run when the controller starts)"
DEPLOY_LOCAL_IMAGES="$LOCAL_IMAGES" docker compose --project-directory "$ROOT" -f docker-compose.yml up -d --pull never controller caddy

ok=0
for _ in $(seq 1 60); do
  if docker compose --project-directory "$ROOT" -f docker-compose.yml exec -T controller python -c "import json,os,sys,urllib.request; d=json.load(urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=4)); db=d.get('database',{}); local=os.environ.get('DEPLOY_LOCAL_IMAGES')=='1'; sys.exit(0 if d.get('status')=='ok' or (local and db.get('connected') and db.get('migrated') and d.get('docker',{}).get('available')) else 1)" >/dev/null 2>&1; then ok=1; break; fi
  sleep 3
done
if [ "$ok" -ne 1 ]; then
  docker compose --project-directory "$ROOT" -f docker-compose.yml logs --tail 80 controller | sed -E 's/(password|token|secret|key)=[^ ]+/\1=<redacted>/Ig' >&2
  fail "the controller did not report healthy; the previous backup is in $ROOT/backups"
fi

printf '{"deployed_at":"%s","source_sha":"%s","build_run_id":"%s","controller_image":"%s","runner_image":"%s"}\n' \
  "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$SOURCE_SHA" "$BUILD_RUN_ID" "$CONTROLLER_IMAGE" "$RUNNER_IMAGE" >> state/deployments.log
note "Deployment recorded in $ROOT/state/deployments.log"
