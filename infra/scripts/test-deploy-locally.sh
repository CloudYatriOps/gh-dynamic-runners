#!/usr/bin/env bash
set -euo pipefail

for name in CONTROLLER_IMAGE RUNNER_IMAGE SOURCE_SHA BUILD_RUN_ID; do
  [ -n "${!name:-}" ] || { echo "ERROR: $name is required" >&2; exit 1; }
done

ROOT="$(mktemp -d /tmp/dr-XXXXXX)"
HTTP_PORT="${TEST_HTTP_PORT:-18080}"
HTTPS_PORT="${TEST_HTTPS_PORT:-18443}"
KEY=/tmp/dr-test-app-key.pem
PROJECT=(docker compose --project-directory "$ROOT" -f "$ROOT/docker-compose.yml")
pass() { echo "ok: $*"; }
fail() { echo "ERROR: $*" >&2; "${PROJECT[@]}" logs --tail 60 controller 2>/dev/null | sed -E 's/(password|token|secret|key)=[^ ]+/\1=<redacted>/Ig' >&2 || true; exit 1; }
cleanup() { "${PROJECT[@]}" down -v >/dev/null 2>&1 || true; sudo rm -rf "$ROOT" "$KEY"; }
trap cleanup EXIT

bash infra/scripts/make-bundle.sh "$ROOT"
openssl genrsa -traditional -out "$KEY" 2048 2>/dev/null

write_env() {
  {
    for name in CONTROLLER_IMAGE RUNNER_IMAGE SOURCE_SHA BUILD_RUN_ID; do printf '%s=%q\n' "$name" "${!name}"; done
    printf 'APP_DOMAIN=runners.example.test\nACME_EMAIL=ops@example.test\nGITHUB_OWNER=acme-labs\nGH_APP_ID=1\nGH_APP_INSTALLATION_ID=1\nRUNNER_GROUP=Default\n'
    printf 'INITIAL_ADMIN_PASSWORD=%q\nGHCR_USER=unused\nGHCR_TOKEN=unused\n' "$1"
  } > "$ROOT/.deploy.env"
  cp "$KEY" "$ROOT/.app-key.pem"
}

deploy() {
  sudo env DEPLOY_LOCAL_IMAGES=1 DEPLOY_PROXY_PORTS="$HTTP_PORT $HTTPS_PORT" PROXY_HTTP_PORT="$HTTP_PORT" PROXY_HTTPS_PORT="$HTTPS_PORT" \
    bash "$ROOT/infra/scripts/remote-deploy.sh" "$ROOT"
}

api() {
  local path="$1" method="$2" body="${3:-}" headers="${4:-{\}}"
  docker exec -i gh-dynamic-runners-controller python - "$path" "$method" "$body" "$headers" <<'PY'
import json, sys, urllib.error, urllib.request
path, method, body, headers = sys.argv[1:5]
req = urllib.request.Request("http://127.0.0.1:8080" + path, data=body.encode() if body else None, method=method, headers=json.loads(headers))
try:
    res = urllib.request.urlopen(req, timeout=10)
    print(res.status); print(res.headers.get("Set-Cookie", "")); print(res.read().decode())
except urllib.error.HTTPError as exc:
    print(exc.code); print(exc.headers.get("Set-Cookie", "")); print(exc.read().decode())
PY
}
has() { [[ "$1" == *"$2"* ]]; }
status() { sed -n 1p; }
cookie_of() { sed -n 2p | sed -E 's/;.*//'; }
sql() { docker exec gh-dynamic-runners-postgres psql -U runners -d runners -Atc "$1"; }

echo "== first deployment"
write_env 'first-password-of-twelve'
deploy
[ ! -e "$ROOT/.deploy.env" ] && [ ! -e "$ROOT/.app-key.pem" ] || fail "delivered secrets were left on the host"
[ "$(sudo stat -c '%a %u' "$ROOT/secrets/github-app.pem")" = "400 10001" ] || fail "App key permissions"
[ "$(sudo stat -c '%a' "$ROOT/state/secrets.env")" = "600" ] || fail "secrets.env permissions"
key_before="$(sudo grep APP_MASTER_KEY "$ROOT/state/secrets.env")"
health="$(api /healthz GET)"
[[ "$health" =~ \"migrated\":\ ?true ]] || fail "database not migrated: $health"
[[ "$health" =~ \"schema_version\":\ ?24 ]] || fail "unexpected schema version: $health"
[ -z "$(docker port gh-dynamic-runners-controller)" ] || fail "the controller publishes a port"
[ -z "$(docker port gh-dynamic-runners-postgres)" ] || fail "postgres publishes a port"
[ "$(docker exec gh-dynamic-runners-controller id -u)" = 10001 ] || fail "controller runs as $(docker exec gh-dynamic-runners-controller id -u)"
[ "$(docker exec gh-dynamic-runners-proxy id -u)" = 10002 ] || fail "proxy runs as root"
code="$(curl -sS "http://127.0.0.1:$HTTP_PORT/healthz" -H "Host: runners.example.test" -o /dev/null -w '%{http_code}')"
[[ "$code" == 200 || "$code" == 308 ]] || fail "Caddy does not answer on $HTTP_PORT: $code"
pass "stack up, migrated to 24, no published controller or database ports, non-root containers"

echo "== first sign-in, forced password change, CSRF, cookies"
login="$(api /api/auth/login POST '{"username":"admin","password":"first-password-of-twelve"}' '{"Content-Type":"application/json"}')"
[ "$(echo "$login" | status)" = 200 ] || fail "seeded admin cannot sign in: $login"
{ has "$login" 'ui_session=' && has "$login" HttpOnly && has "$login" 'SameSite=Strict'; } || fail "session cookie flags: $login"
[[ "$login" =~ \"force_reset\":\ ?true ]] || fail "first admin is not forced to change the password"
! has "$login" '"token"' || fail "login body exposes a token"
cookie="$(echo "$login" | cookie_of)"
out="$(api /api/status GET '' "{\"Cookie\":\"$cookie\"}")"
has "$out" password_change_required || fail "gate before password change: $out"
change='{"current_password":"first-password-of-twelve","new_password":"second-password-of-twelve"}'
out="$(api /api/auth/change-password POST "$change" "{\"Content-Type\":\"application/json\",\"Cookie\":\"$cookie\"}")"
has "$out" csrf_rejected || fail "state change without CSRF header was not rejected as csrf (cookie='${cookie:0:12}...'): $out"
changed="$(api /api/auth/change-password POST "$change" "{\"Content-Type\":\"application/json\",\"Cookie\":\"$cookie\",\"X-Requested-With\":\"gh-dynamic-runners\"}")"
[ "$(echo "$changed" | status)" = 200 ] || fail "password change: $changed"
old_cookie="$cookie"; cookie="$(echo "$changed" | cookie_of)"
[ "$old_cookie" != "$cookie" ] || fail "session was not rotated after the password change"
hdr="{\"Content-Type\":\"application/json\",\"Cookie\":\"$cookie\",\"X-Requested-With\":\"gh-dynamic-runners\"}"
[ "$(api /api/status GET '' "$hdr" | status)" = 200 ] || fail "status after password change"
[ "$(api /api/status GET '' "{\"Cookie\":\"$old_cookie\"}" | status)" = 401 ] || fail "old session still valid after password change"
pass "cookie session, forced reset, CSRF gate, rotation"

echo "== credential encryption at rest"
code="$(api /api/credentials PUT '{"name":"probe","target":"/home/runner/.probe/token","content":"super-secret-material\n","file_name":"token.txt"}' "$hdr" | status)"
[[ "$code" =~ ^20[01]$ ]] || fail "credential save returned $code"
stored="$(sql "select content from credential_configs where name='probe'")"
[[ "$stored" == enc:v1:* ]] || fail "credential content stored unencrypted"
[[ "$stored" != *super-secret* ]] || fail "plaintext inside stored content"
out="$(api /api/credentials GET '' "$hdr")"
! has "$out" super-secret || fail "credential list returns content"
pass "credential content encrypted and never returned"

echo "== sign-in rate limit and log hygiene"
for _ in 1 2 3 4 5; do api /api/auth/login POST '{"username":"admin","password":"wrong-password-value"}' '{"Content-Type":"application/json"}' >/dev/null; done
[ "$(api /api/auth/login POST '{"username":"admin","password":"second-password-of-twelve"}' '{"Content-Type":"application/json"}' | status)" = 429 ] || fail "sixth attempt was not throttled"
logs="$(docker logs gh-dynamic-runners-controller 2>&1)"
! has "$logs" super-secret-material || fail "credential content in logs"
! has "$logs" second-password-of-twelve || fail "password in logs"
! has "$logs" wrong-password-value || fail "attempted password in logs"
pass "throttled after five failures; no secrets in logs"

echo "== logout"
out="$(api /api/auth/logout POST '' "$hdr")"
has "$out" 'Max-Age=0' || fail "logout did not clear the cookie: $out"
[ "$(api /api/status GET '' "$hdr" | status)" = 401 ] || fail "session usable after logout"
pass "logout revokes the session"

echo "== second deployment keeps data and secrets"
write_env 'first-password-of-twelve'
deploy
[ "$(sudo grep APP_MASTER_KEY "$ROOT/state/secrets.env")" = "$key_before" ] || fail "APP_MASTER_KEY was regenerated"
sudo bash -c "ls $ROOT/backups/pre-*.dump" >/dev/null || fail "no pre-upgrade backup was taken"
[ "$(sudo bash -c "wc -l < $ROOT/state/deployments.log")" = 2 ] || fail "deployments.log"
[ "$(sql "select count(*) from credential_configs where name='probe'")" = 1 ] || fail "credential lost on redeploy"
[ "$(sql "select force_reset from ui_users where username='admin'")" = f ] || fail "admin was re-seeded"
pass "redeploy is idempotent: key, data and admin preserved"

echo "== restore from the pre-upgrade backup"
backup="$(sudo bash -c "ls -t $ROOT/backups/pre-*.dump" | head -1)"
sql "delete from credential_configs where name='probe'"
sudo bash -c "cat $backup" | docker exec -i gh-dynamic-runners-postgres pg_restore -U runners -d runners --clean --if-exists >/dev/null 2>&1 || true
[ "$(sql "select count(*) from credential_configs where name='probe'")" = 1 ] || fail "restore did not bring the credential back"
pass "pg_restore from the deploy-time backup"

echo "== invalid App key is refused before anything changes"
write_env 'first-password-of-twelve'
printf 'not a key\n' > "$ROOT/.app-key.pem"
if deploy >/dev/null 2>&1; then fail "an invalid App key was accepted"; fi
[ ! -e "$ROOT/.deploy.env" ] || fail "delivered secrets left behind after refusal"
[ "$(sudo bash -c "wc -l < $ROOT/state/deployments.log")" = 2 ] || fail "a refused deployment was recorded"
pass "invalid key refused; nothing recorded"


echo "all local deployment checks passed"
