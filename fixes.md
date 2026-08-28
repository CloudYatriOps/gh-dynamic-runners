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

## Config-driven check (no code change)

`winfo-rg` and `winfo-runner` are already only referenced in
`config/runners.yml` (`default_group`, `dynamic_label`) — nothing in
`backend/controller/app/*.py` hardcodes either value. Confirmed, not touched.
