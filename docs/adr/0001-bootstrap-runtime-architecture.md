# ADR 0001: Bootstrap, runtime and dynamic-runner boundaries

Status: accepted. Supersedes the SSH-based deployment model assumed by the
earlier `docs/DEPLOYMENT.md` and `.github/workflows/deploy-controller.yml`.

## Context

Local development must not require SSH access to `winfodevops01`, and must
not depend on Claude or any developer holding host credentials. `winfodevops01`
already runs one long-lived, trusted GitHub Actions self-hosted runner
(`runs-on: [self-hosted, linux, oci-bootstrap]`) used today to deploy this
controller. That existing runner is the bootstrap mechanism — not the pool of
ephemeral runners the controller itself creates.

## A. Bootstrap

`.github/workflows/deploy.yml` (renamed from `deploy-controller.yml`) runs
`on: push` to `main` for the paths that make up the platform, plus
`workflow_dispatch`, on `runs-on: [self-hosted, linux, oci-bootstrap]` — the
existing static runner. It rsyncs the checked-out tree to
`/opt/winfo-github-dynamic-runners`, provisions runtime secrets from GitHub
Actions secrets (§E), builds the runner images, and brings the platform up
with `docker compose -f infra/docker/docker-compose.yml up -d --build`, then
verifies `/healthz`. Nothing in this path touches SSH.

## B. Runtime

Once `deploy.yml` finishes, the controller (and later PostgreSQL and the
frontend) run as long-lived Docker Compose services on `winfodevops01`,
independent of the workflow run that started them — the deploy job exits;
the containers keep running. Docker Engine, the controller process, and (once
added) PostgreSQL all live only on `winfodevops01`; the development machine
runs none of them, by design (see `[[winfodevops01-runtime-host]]` — a missing
local Docker daemon is not a defect).

## C. Dynamic runners

Unchanged from the existing implementation, now living in
`backend/controller/app/`: `workflow_job(queued)` webhook → HMAC-verified in
`webhook.py` → `start_runner()` in `runners.py` resolves group/labels →
capacity check → GitHub App registration token → ephemeral Docker container
on `winfodevops01` → runner registers, GitHub assigns the job, runner exits,
the `reaper()` thread archives logs and removes the container.

## D. Authentication — two separate identities

- **Deployment authentication** (`deploy.yml`): the default `GITHUB_TOKEN`
  Actions provides the workflow run, scoped to this repository, used for
  checkout and any future GHCR push. Never reaches the controller.
- **Controller authentication**: the GitHub App
  (`backend/controller/app/github_client.py`), using installation access
  tokens for the GitHub API. This was already the default (`AUTH_MODE=
  github_app`); `deploy.yml` now pins it explicitly rather than leaving it to
  whatever `.env` happened to contain. The `AUTH_MODE=pat` code path stays —
  it's documented as bootstrap/local-testing only, README already frames it
  that way — but the deployment workflow never selects it.

These are deliberately separate credentials with separate blast radii: a
leaked deploy-runner token has repo-level Actions access; a leaked App
installation token has only `organization_self_hosted_runners` (confirmed via
GitHub's docs: JIT/runner-management endpoints require that permission for
GitHub Apps, `admin:org` for classic PATs) — no code, no repo contents, no
admin.

## E. Secrets: GitHub Secrets → protected runtime material

GitHub Actions secrets exist only for the duration of the workflow run; the
controller is a long-running process afterward. `deploy.yml`'s "Provision
runtime secrets" step bridges that gap using the mechanism the compose file
already implements (`./secrets:/run/secrets:ro`, `GITHUB_APP_PRIVATE_KEY_PATH
=/run/secrets/github-app.pem`) — it was previously populated by hand per the
old `docs/DEPLOYMENT.md`; now the workflow does it:

- `infra/docker/secrets/github-app.pem` — written from the
  `CONTROLLER_GITHUB_APP_PRIVATE_KEY` repository secret, `chmod 600`.
- `infra/docker/.env` — non-secret defaults come from the committed
  `infra/docker/.env.example`; `AUTH_MODE`, `GITHUB_APP_ID`,
  `GITHUB_APP_INSTALLATION_ID` and `WEBHOOK_SECRET` are then upserted in
  place by `infra/scripts/render-env.sh`, `chmod 600`.

`render-env.sh` reads secret values only from the process environment
(`ENVIRON`/`${!key}`), never as `awk`/command arguments, so they never appear
in `ps` output on a runner other jobs might share. Values are never `echo`'d
or `cat`'d in the workflow log.

Both files live under `infra/docker/`, are `.gitignore`d, and are excluded
from the rsync deploy (`--exclude /infra/docker/.env --exclude
/infra/docker/secrets`) so a redeploy never overwrites already-provisioned
secrets with a stale checkout. **Known gap, not fixed this commit:** `.env`
still mixes non-sensitive and sensitive values in one file (item 9 asks for
separation). Full separation is the generic-configuration-model step later
in this plan; today's change makes secret provisioning automatic without
redesigning the file format out from under `docker-compose.yml`'s existing
`env_file: .env`.

## F. Webhook: GitHub App webhook, not a separate organization webhook

Decision, backed by GitHub's docs (verified via web search, not assumed):
GitHub Apps can subscribe to `workflow_job` (requires Actions:read, which
this App already needs), and an App has exactly one webhook URL and secret,
configured on the App itself, which then receives events for every
repository the App is installed on. Using the App's own webhook — rather
than a second, separately-administered organization webhook — means one
webhook secret, one place to manage delivery, and a security boundary that
naturally tracks the App's installation scope rather than firing for every
repository in the org regardless of installation. `docs/PREREQUISITES.md` is
updated accordingly (it previously said "organisation webhook"). The
controller's existing `verify_signature()` (HMAC-SHA256 over `WEBHOOK_SECRET`)
is unchanged either way.

## G. Bootstrap-runner exclusion — no hardcoding needed

The controller already has the generic mechanism this requires:
`start_runner()` in `runners.py` returns early with
`"reason": "missing_dynamic_label"` unless the job's labels include
`S.required_label` (config: `REQUIRED_DYNAMIC_LABEL`, default
`winfo-dynamic`). `deploy.yml`'s job runs on
`[self-hosted, linux, oci-bootstrap]` — no dynamic-opt-in label — so the
controller never considers it a provisioning candidate. This is an opt-in
label, not an exclusion list: nothing in the controller ever names
`oci-bootstrap`, `winfo`, or any other current-deployment string. A future
bootstrap runner with a different name needs zero code changes, only to
continue omitting the opt-in label from its `runs-on`. Documented here
per item 6's requirement; no new code was needed.

## H. Remote operations without SSH

`.github/workflows/remote-discovery.yml` runs the existing
`infra/scripts/discover-runtime-host.sh` (already read-only: no destructive
commands, and it only checks *presence* of credential directories, never
reads their contents) on the bootstrap runner, and uploads the output as a
workflow artifact. This replaces the SSH-based discovery attempted earlier
in this session — that attempt is now understood as informational only (the
account had no key/agent configured locally, which was never the intended
access path).

## I. Persistence across redeployments

`infra/docker/logs/` and `infra/docker/secrets/` are host bind-mounts,
outside any container's lifecycle, and excluded from the deploy rsync — a
redeploy's `docker compose up -d --build` recreates containers, not the bind
sources. This is the same idempotency property PostgreSQL's data directory
will need once it's added (later step); it is not implemented in this
commit — no PostgreSQL exists yet.

## J. Security boundaries (current state, not all fixed yet)

1. **Repo secrets vs. code** — never committed, never printed (§E). Enforced today.
2. **Deploy-runner privilege vs. controller-App privilege** — separate
   credentials, separate scopes (§D). Enforced today.
3. **Controller vs. Docker socket** — the controller still mounts the Docker
   socket read-write (`docker-compose.yml`), which is host-root-equivalent.
   This is the critical finding from the earlier security pass and is
   **not yet fixed** — it's item 11/12 in the implementation order, not this
   commit. Flagging it again here so it isn't silently dropped.
4. **Ephemeral runner vs. cloud credentials** — per-profile, presence-gated
   mounting is designed (`host_auth_mounts()`) but not yet capability-scoped
   per runner profile; that's the credential-isolation step, later.
5. **Webhook ingress vs. unauthenticated endpoints** — `/github/webhook` is
   HMAC-verified (enforced today); `/healthz` and `:9090/metrics` remain
   unauthenticated (unchanged, deferred — no admin API exists yet to extend).

## Non-goals for this commit

Per the recommended order, this commit is steps 3–4 only (deploy workflow,
remote-discovery workflow) plus this ADR. It does **not** touch: generic
configuration model, PostgreSQL, runner profiles, credential isolation, the
Docker-socket finding, structured/redacted logging, the frontend, the
scheduler, or GHCR. Each lands with its own step and its own verification.
