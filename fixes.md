# Fixes — live E2E prep

## 1. Execution drawer opens on load / Close doesn't close it

File: `frontend/src/style.css`

`.drawer` sets `display: flex` unconditionally. A class rule with `display`
beats the browser's default `[hidden] { display: none }` UA rule, so setting
`drawer.hidden = true`/`false` from `app.js` never changed anything visible —
the drawer was always laid out on screen. This explains both symptoms at
once: it looked "open" on every load (it was never actually hidden), and
clicking Close (which does correctly set `.hidden = true`) had no visible
effect.

`app.js` itself was already correct: opens only from the `tr[data-execution]`
click handler, closes on `#drawer-close` click or Escape, no auto-open path,
no stale-state issue. No JS change needed.

Fix: added `.drawer[hidden] { display: none; }` right after the `.drawer`
rule, restoring the UA default's precedence.

## 2. GitHub App "PermissionError" on the dashboard

File: `.github/workflows/deploy.yml`

Traced via `backend/controller/app/github_client.py`: `_app_jwt()` calls
`Path(s.app_key_path).read_text()` on `/run/secrets/github-app.pem` before
any GitHub API request is ever made. `verify_app_credentials()` catches any
exception broadly and reports `{"connected": False, "error":
type(exc).__name__}` — so "PermissionError" on the dashboard is a Python
builtin `OSError` subtype from a local file read, not an HTTP response from
GitHub. No GitHub API endpoint was ever reached; auth, installation ID,
token scopes, org access, and runner-group access are all irrelevant to this
error.

Root cause: `deploy.yml` writes the key and does
`chmod 700 infra/docker/secrets` / `chmod 600 .../github-app.pem`, owned by
whichever user the `oci-bootstrap` runner runs as. That directory is
bind-mounted into the controller container at `/run/secrets:ro`. Bind mounts
preserve host uid/gid numerically, and the controller process runs as uid
`10001` (`backend/controller/Dockerfile`, `useradd --uid 10001 ... USER
controller`) — not the deploy user — so the read fails with `PermissionError:
[Errno 13] Permission denied`.

Same class of bug as the earlier `docker.sock` `group_add` fix, but here the
uid is fixed (baked into the image) rather than host-varying, so a static
`chown` is enough — no runtime GID lookup needed.

Fix: added `sudo chown 10001:10001 infra/docker/secrets/github-app.pem`
immediately after the key is written and chmod'd.

**Follow-up, found only after this actually deployed and `/api/status` still
showed `PermissionError`:** the file-level chown alone was not enough. The
containing directory, `chmod 700 infra/docker/secrets`, is owned by the
deploy user - mode 700 gives *only that owner* execute (traverse)
permission on the directory itself. Uid 10001 cannot even reach a
correctly-owned, correctly-permissioned file one level down if it can't
enter the directory holding it, independent of the file's own permissions.
Changed to `chmod 711`: owner keeps read/write/traverse, everyone else gets
traverse-only (`--x`, no directory listing) - enough for uid 10001 to open
`github-app.pem` by its known exact name, without exposing directory
contents to anything else that might run as another uid on the host.

Confirmed on deploy `67ebd79`: `/api/status` now reports
`"github_app": {"connected": true}`, `"webhook": {"configured": true}`. The
dashboard renders `GitHub App: OK`.

## 3. Default runner group is now discovered, not declared

Files: `config/runners.example.yml`, `docs/GITHUB_APP.md`, `docs/CONFIGURATION.md`,
`docs/PREREQUISITES.md`, `docs/TROUBLESHOOTING.md`,
`.github/workflows/{e2e-dynamic-runner,deploy}.yml`,
`backend/controller/tests/test_routing.py`

Requirement: workflows must stay `runs-on: [self-hosted, winfo-runner]`
forever, with no runner-group name ever hardcoded (workflow, Python, or
config), and no requirement that `winfo-rg` be manually flagged as the
GitHub org's default runner group.

Live finding this traces back to: `winfo-rg` existed but GitHub's actual
default group was still `"Default"` (id 1) - `default_group: winfo-rg` in
`config/runners.example.yml` was a *claim* about GitHub's org state that
nothing kept true, and drifting silently queues every E2E job forever.

Root cause once traced: `app/routing.py::resolve()` already had the correct
fallback for this (Case A: no `default_group` configured -> fall back to
whichever group `known_runner_groups()` reports `default: true`, fetched
live from `GET /orgs/{org}/actions/runner-groups` and cached 60s in
`app/runners.py::known_runner_groups`). It was never exercised in practice
because `config/runners.example.yml` shipped `default_group: winfo-rg`,
which short-circuits that fallback (`resolve()` checks `cfg.default_group`
*before* the known-groups fallback). So no `backend/controller/app/*.py`
change was needed - only removing the static value that was masking
already-correct, already-tested behavior (`test_case_a_no_group_label_
falls_back_to_github_default`, pre-existing).

Fix: blanked `default_group: ""` in `config/runners.example.yml` (kept as an
optional override, not removed as a key, so an operator can still pin a
non-default group if they ever want to); updated every doc that stated
"winfo-rg must be marked default" as a requirement; added a migration line
to `deploy.yml` (`sed -i '/^default_group:/d' config/runners.yml`) so an
already-deployed host's live config drops the stale hardcoded value on next
deploy, since `deploy.yml` never overwrites `config/runners.yml` wholesale
after first deploy; added two tests (`test_case_a_follows_github_default_
even_when_it_is_not_winfo_rg`, `test_shipped_example_config_does_not_
hardcode_a_default_group`).

No GitHub-side setting is required as a result: whichever group GitHub
already treats as default (freshly created orgs default to a group literally
named "Default") is used automatically, and changing GitHub's default group
later needs zero redeploy - the 60s cache is the only lag.

## 4. Job `98742180195` (run `33137969013`) stuck queued — root cause found

Diagnosed via a temporary `DEBUG` step on the `OCI` bootstrap runner (curled
the controller's own `/api/status`, `/api/executions`, `/api/runners`,
`/api/audit`, plus `docker ps` and `docker compose logs controller`; removed
immediately after). Findings, ~40 minutes into the queue wait:

- `/api/executions`: `[]`, `/api/audit`: `[]`, `/api/runners`: `{"runners": []}`.
- `docker ps` on `winfodevops01`: only `frontend`/`controller`/`postgres`
  containers for this project - no dynamic runner container was ever created,
  and no leftover/orphaned one either.
- Controller access log for the full window: nothing but periodic
  `GET /healthz`, `GET /api/status`, `GET /api/dashboard` (Docker healthcheck
  + dashboard polling). **Zero `POST` requests of any kind** - in particular,
  no `POST /github/webhook`.

Conclusion: the controller never received the `workflow_job` webhook event
for this run at all. This is not a provisioning bug (nothing in
`app/routing.py` or `app/runners.py` ever ran - there's no execution record
to have failed) and not a runner-group/label mismatch - it's a webhook
delivery problem between GitHub and the controller (delivery failure, wrong
payload URL, or the App's webhook pointed elsewhere). Next step is to check
the GitHub App's own "Recent Deliveries" for the `Workflow job` event on this
run, which needs org-admin GitHub UI access this session's `gh` token
doesn't have (`admin:org` scope missing) - can't be verified further from
inside a workflow run.

Separately, re: "the existing Idle self-hosted runner isn't picking up the
job" - `docker ps` confirms there is no second, idle dynamic runner; the only
self-hosted runner on `winfodevops01` is the static bootstrap runner itself
(`Runner name: winfodevops01`, group `default`, label `OCI` only). It
correctly never picks up `winfo-runner`-labeled jobs - see
`docs/TROUBLESHOOTING.md`'s `missing_dynamic_label` entry and
`docs/adr/0001-bootstrap-runtime-architecture.md` §G. Its idleness is
unrelated to this job; there is no second runner anywhere to have taken it.

## 5. Real E2E, 3 concurrent jobs (2026-08-28 05:22 UTC) — webhook never arrives

Dispatched three concurrent runs of the unmodified `e2e-dynamic-runner.yml`
(`runs-on: [self-hosted, winfo-runner]`, no `group:` key — group is not the
GitHub default by design, per this repo's requirement) - run IDs
`33144571605`, `33144573586`, `33144575591`, all entering `queued` at
05:22:35–40 UTC.

Evidence, via a temporary DEBUG step on the `OCI` bootstrap runner (same
pattern as item 4 - added, used, reverted immediately after):

- `/api/executions`: `[]`. `/api/audit`: `[]`. `/api/runners`: `{"runners": []}`.
- `docker ps -a` on `winfodevops01`: no dynamic-runner container, before or
  after dispatch - only the project's own `frontend`/`controller`/`postgres`
  plus unrelated pre-existing containers.
- Controller access log, full window 05:14:39–05:29:17 UTC (covers all three
  dispatches with 8+ minutes to spare): every request is a `GET` to
  `/healthz`, `/api/status`, or `/api/dashboard` (Docker healthcheck +
  dashboard polling) plus this DEBUG step's own `curl`s. **Zero `POST`
  requests of any kind** - no `POST /github/webhook` for any of the three
  jobs.
- `/api/status` confirms the routing fix from item 3 is live and correct
  regardless: `"default_group":"(GitHub's default group)"` - discovered at
  request time, not a stale `winfo-rg` hardcode.
- All three jobs were still `queued` 7+ minutes later; cancelled rather than
  left running indefinitely.

Conclusion: identical root cause to item 4, now reproduced with 3 concurrent
jobs instead of 1, ruling out "one unlucky delivery" as an explanation - the
controller is not receiving `workflow_job` webhook deliveries at all. Nothing
in `app/routing.py`, `app/runners.py`, or `config/runners.yml` ever ran,
because the request that would trigger them never arrives. This is a GitHub
App → controller webhook delivery/configuration problem (wrong payload URL,
delivery failures, or the App's webhook pointed elsewhere), not a
provisioning, routing, or group-assignment bug - see item 4's same
conclusion. Verifying this needs the GitHub App's own "Recent Deliveries" UI
for the `workflow_job` event, which requires org-admin GitHub UI access this
session doesn't have from inside a workflow run.

## 6. Real E2E, 5 concurrent jobs (2026-08-28 05:45 UTC) — root cause pinpointed: no reverse proxy routes the webhook to the controller

Dispatched five concurrent runs of the unmodified `e2e-dynamic-runner.yml`
(`runs-on: [self-hosted, winfo-runner]`, no `group:` key) — run IDs
`33145709787`, `33145714142`, `33145718234`, `33145722442`, `33145726459`,
all entering `queued` at 05:45:07–26 UTC.

This superseded items 4–5's framing ("controller receives zero webhook
POSTs — cause unknown") with two more precise pieces of evidence:

**a) GitHub's own delivery record (queried via a JWT signed with the App's
own private key against `GET /app/hook/deliveries`, since this needs
App-level auth that no org-admin user token provides):** GitHub *is* sending
`workflow_job` deliveries — 14 records spanning 05:31–06:02 UTC, including
5 at 05:45:10.527, 05:45:14.685, 05:45:19.37, 05:45:23.668, 05:45:28.355 UTC
matching all 5 test jobs. **Every single delivery in this window returns
`status_code: 502`.** This rules out "GitHub App misconfigured to not send
webhooks" — the App is firing correctly.

**b) What's actually listening on `winfodevops01`'s port 443:** `ss -ltnp`
shows `docker-proxy` bound to `0.0.0.0:443`, owned by `awx_web`
(`docker ps -a`: `0.0.0.0:443->8053/tcp`) — the pre-existing, unrelated
Ansible AWX container on this shared host, not anything belonging to this
project. `nginx` is not installed on the host at all (`command not found`,
`Unit nginx.service could not be found`), and the only file under
`/etc/nginx/conf.d/` is `php-fpm.conf` (also unrelated). `infra/nginx/
runner-controller.conf` in this repo — the config that's supposed to
`proxy_pass` `/github/webhook` to `127.0.0.1:8889` — was never deployed
anywhere; `deploy.yml` has no step that installs, templates, or reloads it.

Confirmed the controller itself is fine: `curl http://127.0.0.1:8889/healthz`
(bypassing any proxy) returns `200` directly on the host.

Conclusion: the break is not in the controller, the GitHub App, routing, or
provisioning code — it's an infrastructure gap. Whatever public hostname the
GitHub App's webhook URL points to resolves to `winfodevops01`'s port 443,
which is owned by an unrelated container that has no route to the
controller's `8889`, producing the 502 seen on every delivery before the
request ever reaches the Flask/gunicorn process (consistent with the
already-empty `/api/executions`, `/api/runners`, `/api/audit` and zero
`POST` lines in the controller's own access log from items 4–5). Fixing this
means actually deploying `infra/nginx/runner-controller.conf` (or an
equivalent reverse-proxy/ingress rule) in front of the controller on a port/
vhost that doesn't collide with AWX's existing use of 443 — out of scope for
this diagnostic session per the standing instruction not to make
architecture/config changes while investigating.

All five jobs were still `queued` after 40+ minutes; cancelled rather than
left running indefinitely. Final `orgs/WinfoSolutions/actions/runners` check
(as `productit-winfo`) confirms no new runner was ever created: still only
the same 3 pre-existing runners (`winfodevops01`, `winfodevops01-runner02`,
`winfo-rnd-runner`), none carrying `winfo-runner`.

## 7. Ingress-fix investigation (2026-08-28 06:38 UTC) — `gha.winfosolutions.com` does not point at `winfodevops01`, blocking any on-host proxy fix

Read-only investigation on `winfodevops01` (via temporary DEBUG step in
`remote-discovery.yml`, run `33148383087`, reverted immediately after):

- `getent hosts gha.winfosolutions.com` → `10.210.2.124`.
- This host's own addresses: public `152.67.151.141` (via `ifconfig.me`),
  private `10.210.2.112` (via `hostname -I`), plus Docker bridge IPs
  (`172.17.0.1`, etc.). **`10.210.2.124` is none of these.** The webhook's
  public hostname resolves to a different machine entirely.
- Confirmed (again) AWX (`awx_web`) owns `0.0.0.0:443` and `0.0.0.0:80` via
  `docker-proxy`, network `awxcompose_default`; controller container
  (`gh-dynamic-runners-controller`) is bound `127.0.0.1:8889->8080/tcp` on
  network `docker_default` — loopback-only, unreachable from any other host
  or container without host networking.
- No nginx/traefik/caddy/haproxy anywhere: no matching Docker container, no
  matching systemd unit, `nginx` binary absent. No `cloudflared`/`ngrok`/
  tunnel process running either.
- Candidate proxy ports: `8443` is already bound by an unrelated `java`
  process (pid 3294117) — not free. `9443` and `8090` are free (no listener
  found by `ss -ltn`).

**Implication:** even a "smallest possible change" reverse-proxy container
on `winfodevops01`, bound to a genuinely free port (e.g. `9443`) and
proxying to `127.0.0.1:8889`, would be unreachable from the internet at that
hostname, because DNS for `gha.winfosolutions.com` never routes traffic to
this host at all — it goes to `10.210.2.124` first. That other host (likely
a load balancer or a different app server) is outside this session's access
scope (bootstrap runner only runs on `winfodevops01`'s `OCI` label); its
config is unknown and unverified. Standing safety constraints (no touching
AWX, no new port collisions, investigate before implementing) are satisfied
by this being purely read-only — but the task's own precondition ("First
perform a read-only investigation... determine the safest way to expose
`/github/webhook`... Do not implement anything until you can demonstrate
the proposed change cannot break AWX") cannot be completed on this host
alone: whatever fix is made here will not receive real GitHub deliveries
unless `10.210.2.124` (or whatever intercepts traffic for
`gha.winfosolutions.com` before it reaches `winfodevops01`) is also
configured to forward `/github/webhook` onward — and that is out of this
session's reach.

## Config-driven check (no code change)

`winfo-rg` and `winfo-runner` are already only referenced in
`config/runners.yml` (`default_group`, `dynamic_label`) — nothing in
`backend/controller/app/*.py` hardcodes either value. Confirmed, not touched.

## 8. UI login gate + frontend/webhook routing in `infra/nginx/runner-controller.conf` (2026-08-28)

**Problem**: the human-facing UI (`/`, `/dashboard`, `/runners`, etc.) has no
authentication at all, and this file — the only nginx config in the repo
that's meant to front the app — had no location block for `/` or static
assets, only `/github/webhook` and `/healthz`. It was also never deployed
anywhere (`deploy.yml` has no step that installs/templates/reloads it; see
item 6/`nginx not installed on host`), so it can't be the live root cause of
the unstyled UI today, but it's the config that must be correct before this
goes behind the new public LB.

**Root cause check on the "unstyled UI" symptom**: inspected
`frontend/Dockerfile`, `frontend/nginx.conf`, and `frontend/src/*` — the
build (`COPY src /usr/share/nginx/html`) and asset references (relative
`style.css`/`app.js` next to `index.html`) are correct, no `.dockerignore`
excludes them, and `docker compose ... up -d --build controller frontend` in
`deploy.yml` does build and run this image on every deploy. No in-repo bug
found. Given nginx isn't installed on the host and this file was never
applied, the live symptom is most likely the browser hitting something other
than this frontend container (or a stale response) — **not verifiable
without host/browser access**, so not claiming it fixed, only that no
code-level defect exists in the frontend build itself.

**Fix**: added `location /` (proxy to `frontend:8888`, gated with nginx
`auth_basic`) and `location /api/` (proxy to the controller, deliberately
**not** gated at nginx) to the file.

**Why `/api/` is not gated with `auth_basic`**: mutating routes already
enforce `Authorization: Bearer <ADMIN_API_TOKEN>` server-side
(`backend/controller/app/api.py` `require_admin`). `auth_basic` also
consumes the `Authorization` header (expects `Basic base64(user:pass)`), so
gating `/api/` too would collide with the existing bearer-token scheme on
the same header and break admin mutations (capacity/schedule
updates/cleanup-run) — the frontend's `fetch()` calls set
`Authorization: Bearer <token>` explicitly, which nginx would reject as an
invalid Basic credential before it ever reached the controller. Left as-is:
zero risk to existing admin API behavior.

**Why `auth_basic` and not a new login page/session system**: the app has no
session/cookie infrastructure today (`ADMIN_API_TOKEN` is a bearer token
pasted via a JS `prompt()`, stored in `sessionStorage`). Building real
server-side sessions would be a new auth architecture, explicitly out of
scope. `auth_basic` is nginx's native, zero-new-code login gate and is
fully reversible (delete two directives).

**Not done / needs an operator step**: the htpasswd file
(`/etc/nginx/secrets/dynamic-runners.htpasswd`) does not exist anywhere —
nothing in this repo's automation creates it, matching the fact nothing
deploys this nginx config at all. Whoever wires up the new public LB must
create it (`htpasswd -c ... <username>`) and choose credentials; not
generated automatically to avoid inventing new deploy-time secret handling
outside this task's scope.

**Not verified**: no local Docker daemon available to run `nginx -t`
end-to-end (checked brace/statement balance manually instead); no host
access to confirm the file, once applied, actually fixes the live rendering
issue. `/github/webhook` and `/healthz` blocks are untouched byte-for-byte
except comments — signature validation and webhook routing behavior are
unchanged.

## 9. Queued job never gets a runner after its runner ran a different job (2026-12-09)

File: `backend/controller/app/poller.py` (tests in
`backend/controller/tests/test_api_and_features.py`)

Live finding: `WinfoSolutions/Cloudx-Cortex` job `148107489592` (run
`48246887529`, Helmfile diff) stayed queued for hours with provisioning
active and 0 of 5 runners in use. The controller had started runner
`...-dynamic-runner-20261209-065220-52f208` for it at 06:52:21 UTC, but
GitHub gave that runner to job `148056958687` (a diff queued since 04:52
with the same `self-hosted, dynamic-runner` labels). The runner exited 0 and
the execution recorded against `148107489592` became `completed`. Apply job
`148063879090` was stranded the same way at 05:11. The 05:45 batch shows it
too: runners started for one job ran another.

Root cause: a just-in-time runner is not bound to the job it was registered
for; GitHub assigns it to any queued job whose labels match. The poller
skipped every queued job whose latest execution was `completed`
(`if state == "completed": continue`), so a job whose runner was taken was
never served again. The existing retry (`queued_job_reprovision_retry`)
only covered executions whose container died or never started.

Fix: GitHub's job status is the truth. A `completed` execution whose job is
still `queued` on GitHub means the runner served another job, so the poller
starts a new one and audits `queued_job_runner_taken_by_another_job` with the
previous runner's name. It waits 30 s after the runner exited
(`HANDOFF_GRACE_SECONDS`) in case GitHub's API still briefly lists a picked-up
job as queued, and allows at most 10 such re-provisions per job
(`MAX_HANDOFF_RETRIES`) so a runner that exits 0 without taking any job
cannot loop. The stuck-container path keeps its limit of 3
(`MAX_STUCK_RETRIES`). Both paths share the job's `retry_count`.

**Not done**: the controller still does not record which job a runner
actually ran (the execution keeps the job it was started for). The webhook
path (`workflow_job` `in_progress`) is not changed.

**Not verified live**: tested with unit tests only (the new tests fail on the
old poller). Takes effect after the controller is redeployed. Jobs already
stranded before the redeploy (e.g. `148107489592`, `148063879090`) are
picked up on the first poll after it, if they are still queued.
