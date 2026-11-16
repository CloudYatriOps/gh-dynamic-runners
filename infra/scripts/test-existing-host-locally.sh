#!/usr/bin/env bash
set -euo pipefail

for name in CONTROLLER_IMAGE RUNNER_IMAGE SOURCE_SHA BUILD_RUN_ID; do
  [ -n "${!name:-}" ] || { echo "ERROR: $name is required" >&2; exit 1; }
done

NEW="$(mktemp -d /tmp/dr-new-XXXXXX)"
OLD="$(mktemp -d /tmp/dr-old-XXXXXX)"
NET=dr-old-network
PORT="${TEST_PROXY_PORT:-18888}"
KEY=/tmp/dr-adopt-app-key.pem
TEST_CONTAINERS=(gh-dynamic-runners-controller gh-dynamic-runners-frontend gh-dynamic-runners-postgres gh-dynamic-runners-proxy bystander-service)

pass() { echo "ok: $*"; }
fail() { echo "ERROR: $*" >&2; exit 1; }
has() { [[ "$1" == *"$2"* ]]; }
sql() { docker exec gh-dynamic-runners-postgres psql -U runners -d runners -Atc "$1"; }
started() { docker inspect "$1" --format '{{.Id}} {{.State.StartedAt}}'; }
running() { [ "$(docker inspect "$1" --format '{{.State.Running}}' 2>/dev/null)" = true ]; }

teardown() {
  local c
  for c in $(docker ps -aq --filter name='gh-dynamic-runners-' --filter name='bystander-service'); do docker rm -f "$c" >/dev/null 2>&1 || true; done
  docker volume rm gh-dynamic-runners-postgres-data gh-dynamic-runners-controller-logs >/dev/null 2>&1 || true
  docker network rm "$NET" gh-dynamic-runners_default >/dev/null 2>&1 || true
}
trap 'teardown; sudo rm -rf "$NEW" "$OLD" "$KEY"' EXIT
teardown

openssl genrsa -traditional -out "$KEY" 2048 2>/dev/null

setup_existing_stack() {
  teardown
  sudo rm -rf "$OLD"/* "$NEW"/*
  mkdir -p "$OLD/config" "$OLD/infra/docker/logs" /tmp/dr-host-home
  sudo chown 10001:10001 "$OLD/infra/docker/logs"
  sed -e "s|\${RUNNER_IMAGE}|$RUNNER_IMAGE|g" -e 's|${RUNNER_GROUP}|Default|g' config/runners.example.yml > "$OLD/config/runners.yml"
  cat > "$OLD/infra/docker/.env" <<EOF
GITHUB_ORG=acme-labs
GITHUB_ORG_URL=https://github.com/acme-labs
GITHUB_APP_ID=1
GITHUB_APP_INSTALLATION_ID=1
DATABASE_PASSWORD=old-database-password
ADMIN_API_TOKEN=old-admin-token
HOST_HOME=/tmp/dr-host-home
K8S_ENABLED=false
RELEASE_APP=
LOG_LEVEL=INFO
EOF
  docker network create "$NET" >/dev/null
  docker run -d --name gh-dynamic-runners-postgres --network "$NET" --network-alias postgres \
    -e POSTGRES_PASSWORD=old-database-password -e POSTGRES_USER=runners -e POSTGRES_DB=runners \
    -v gh-dynamic-runners-postgres-data:/var/lib/postgresql/data postgres:17-alpine >/dev/null
  for _ in $(seq 1 30); do docker exec gh-dynamic-runners-postgres pg_isready -U runners >/dev/null 2>&1 && break; sleep 2; done
  sql "create table marker (v text); insert into marker values ('keep-me')" >/dev/null
  docker run -d --restart unless-stopped --name gh-dynamic-runners-controller nginx:alpine >/dev/null
  docker run -d --restart unless-stopped --name gh-dynamic-runners-frontend -p "$PORT:80" nginx:alpine >/dev/null
  docker run -d --name bystander-service nginx:alpine >/dev/null
}

write_deploy_env() {
  {
    for name in CONTROLLER_IMAGE RUNNER_IMAGE SOURCE_SHA BUILD_RUN_ID; do printf '%s=%q\n' "$name" "${!name}"; done
    printf 'GHCR_USER=unused\nGHCR_TOKEN=unused\nADOPT_ROOT=%s\nADOPT_ENV_FILE=%s\nADOPT_APP_KEY=%s\nADOPT_NETWORK=%s\nADOPT_DB_CONTAINER=gh-dynamic-runners-postgres\nPROXY_HTTP_PORT=%s\n' \
      "$OLD" "$OLD/infra/docker/.env" "$KEY" "$NET" "$PORT"
  } > "$NEW/.deploy.env"
}

deploy() {
  bash infra/scripts/make-bundle.sh "$NEW"
  write_deploy_env
  sudo env DEPLOY_LOCAL_IMAGES=1 DEPLOY_HEALTH_ATTEMPTS="${1:-40}" bash "$NEW/infra/scripts/existing-host-deploy.sh" "$NEW"
}

echo "== scenario 1: adopt a running stack"
setup_existing_stack
db_before="$(started gh-dynamic-runners-postgres)"
bystander_before="$(started bystander-service)"
old_controller_id="$(docker inspect gh-dynamic-runners-controller --format '{{.Id}}')"
old_frontend_id="$(docker inspect gh-dynamic-runners-frontend --format '{{.Id}}')"
deploy
[ "$(started gh-dynamic-runners-postgres)" = "$db_before" ] || fail "the database container was restarted or recreated"
[ "$(started bystander-service)" = "$bystander_before" ] || fail "an unrelated container was touched"
[ "$(sql "select v from marker")" = "keep-me" ] || fail "database data changed"
[ "$(sql "select max(version) from schema_migrations")" = 24 ] || fail "the existing database was not migrated to 24"
renamed_controller="$(docker ps -a --filter name='^gh-dynamic-runners-controller-previous-' --format '{{.Names}}')"
renamed_frontend="$(docker ps -a --filter name='^gh-dynamic-runners-frontend-previous-' --format '{{.Names}}')"
[ -n "$renamed_controller" ] && [ -n "$renamed_frontend" ] || fail "the old containers were not kept under a -previous name"
[ "$(docker inspect "$renamed_controller" --format '{{.Id}}')" = "$old_controller_id" ] || fail "the old controller is not the same container"
[ "$(docker inspect "$renamed_frontend" --format '{{.Id}}')" = "$old_frontend_id" ] || fail "the old frontend is not the same container"
running "$renamed_controller" && fail "the old controller is still running"
[ "$(docker inspect "$renamed_controller" --format '{{.HostConfig.RestartPolicy.Name}}')" = no ] || fail "the old controller would restart on boot"
running gh-dynamic-runners-controller && running gh-dynamic-runners-proxy || fail "the new controller or proxy is not running"
[ "$(docker inspect gh-dynamic-runners-controller --format '{{index .Config.Labels "com.docker.compose.project"}}')" = gh-dynamic-runners ] || fail "the new controller is not in the new project"
code="$(curl -sS "http://127.0.0.1:$PORT/healthz" -o /dev/null -w '%{http_code}')"
[ "$code" = 200 ] || fail "the proxy does not serve /healthz on $PORT (got $code)"
page="$(curl -sS "http://127.0.0.1:$PORT/")"
has "$page" "<html" || fail "the proxy does not serve the console"
pass "adopted: database, data and bystander untouched; old containers kept; new stack serving on $PORT"

echo "== proxy hop handling and cookies behind a load balancer"
curl -sS -o /dev/null -X POST "http://127.0.0.1:$PORT/api/auth/login" -H 'Content-Type: application/json' -H 'X-Forwarded-For: 9.9.9.9' -d '{"username":"nobody","password":"wrong-password-value"}'
recorded="$(sql "select ip from login_attempts order by id desc limit 1")"
[ "$recorded" = "9.9.9.9" ] || fail "client address recorded as '$recorded' instead of the forwarded client 9.9.9.9"
pass "the forwarded client address is what the sign-in limiter sees"

echo "== scenario 1b: a second deployment is an upgrade, not a second swap"
key_before="$(sudo bash -c "grep APP_MASTER_KEY $NEW/state/secrets.env")"
deploy
[ "$(docker ps -a --filter name='-previous-' --format '{{.Names}}' | wc -l)" = 2 ] || fail "a redeploy created extra -previous containers"
[ "$(sudo bash -c "grep APP_MASTER_KEY $NEW/state/secrets.env")" = "$key_before" ] || fail "APP_MASTER_KEY changed"
[ "$(started gh-dynamic-runners-postgres)" = "$db_before" ] || fail "the database container changed on redeploy"
[ "$(sql "select v from marker")" = "keep-me" ] || fail "data lost on redeploy"
pass "redeploy keeps the key, the database and the two kept containers"

echo "== scenario 2: an unhealthy new controller restores the old stack"
setup_existing_stack
db_before="$(started gh-dynamic-runners-postgres)"
bystander_before="$(started bystander-service)"
sed -i 's/^DATABASE_PASSWORD=.*/DATABASE_PASSWORD=wrong-password/' "$OLD/infra/docker/.env"
if deploy 6; then fail "a deployment with a broken database password was reported successful"; fi
running gh-dynamic-runners-controller && running gh-dynamic-runners-frontend || fail "the old controller and frontend were not restored"
[ -z "$(docker ps -a --filter name='-previous-' -q)" ] || fail "renamed containers were left behind after the rollback"
[ "$(docker inspect gh-dynamic-runners-controller --format '{{.Config.Image}}')" = nginx:alpine ] || fail "the restored controller is not the original"
running gh-dynamic-runners-proxy && fail "the new proxy is still running after the rollback"
[ "$(started gh-dynamic-runners-postgres)" = "$db_before" ] || fail "the database container changed during a failed deployment"
[ "$(started bystander-service)" = "$bystander_before" ] || fail "an unrelated container was touched during a failed deployment"
pass "rolled back: old controller and frontend running again, database and bystander untouched"

echo "== scenario 3: missing prerequisites stop before anything is changed"
setup_existing_stack
db_before="$(started gh-dynamic-runners-postgres)"
rm -f "$OLD/config/runners.yml"
if deploy 6 >/dev/null 2>&1; then fail "deployment continued without the runner configuration"; fi
running gh-dynamic-runners-controller && running gh-dynamic-runners-frontend || fail "the old stack was disturbed by a refused deployment"
[ -z "$(docker ps -a --filter name='-previous-' -q)" ] || fail "containers were renamed by a refused deployment"
pass "refused before any change"

echo "all existing-host deployment checks passed"
