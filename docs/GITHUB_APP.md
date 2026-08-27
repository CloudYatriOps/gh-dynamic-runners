# GitHub App, secrets and webhook setup

Four distinct things, deliberately kept separate:

| Layer | What it is | Where it lives |
|---|---|---|
| **App configuration** | the App's identity, permissions, webhook URL/secret | GitHub → Developer settings → GitHub Apps |
| **App installation** | granting the App access to the organisation | GitHub → Organisation → GitHub Apps |
| **Actions repository secrets** | what `deploy.yml` reads at deploy time | Repo → Settings → Secrets and variables → Actions |
| **Runtime controller secrets** | files the running controller reads | `infra/docker/{.env,secrets/}` on `winfodevops01`, written by `deploy.yml` |

Actions secrets exist only for the duration of a workflow run. The controller
is long-lived, so `deploy.yml` copies the material into the runtime layer once
per deploy. Nothing is baked into an image and nothing is committed.

## Two jobs, one App: authentication ≠ webhook

Both are configured on the same GitHub App, but they are not the same thing
and neither substitutes for the other:

| | GitHub App **authentication** | GitHub App **webhook** |
|---|---|---|
| Direction | controller → GitHub (outbound) | GitHub → controller (inbound) |
| Mechanism | App JWT → installation access token (`app/github_client.py::api_token`, cached, refreshed 5 min before expiry) | HTTP POST to `/github/webhook`, HMAC-verified (`app/webhook.py::verify_signature`) |
| Used for | every REST call the controller makes: list runner groups, generate JIT config, list/delete org runners | learning that a job exists at all - `queued`/`in_progress`/`completed` |
| Configured via | App ID + installation ID + private key (`CONTROLLER_GITHUB_APP_*` secrets) | webhook URL + webhook secret (`CONTROLLER_WEBHOOK_SECRET`), set on the App itself in step 1 |
| Breaks how | `/api/status`'s `github_app.connected` goes `false` | webhook deliveries 401, or never arrive |

Losing one does not affect the other in the failure modes that matter: an
expired/misconfigured installation token still lets the webhook receive
events (they just can't be acted on, since provisioning needs an API call);
a webhook misconfiguration doesn't stop the controller from authenticating
- it just never hears about new jobs.

## 1. Create the App

Developer settings → GitHub Apps → New GitHub App.

- **Webhook URL**: `https://<controller-host>/github/webhook`
- **Webhook secret**: a fresh random value — `./infra/scripts/create-webhook-secret.sh`
- **Subscribe to events**: **Workflow job** only.

### Permissions — exactly these, nothing more

| Scope | Permission | Access | Why |
|---|---|---|---|
| Organisation | **Self-hosted runners** | Read and write | every endpoint below |
| Repository | **Actions** | Read-only | required to receive the `workflow_job` webhook |
| Repository | **Metadata** | Read-only | mandatory for every App |

That is the complete set. In particular the App needs **no** Contents, Packages,
Administration, or Members access. Fine-grained-token equivalents are
"Self-hosted runners (org) = write"; classic PATs would need `admin:org`, which
is one reason the controller uses an App and not a PAT.

### Endpoints actually called (every permission above traced to a call)

| Endpoint | Called by | Why |
|---|---|---|
| `GET /orgs/{org}/actions/runner-groups` | `app/routing.py` via `app/runners.py::known_runner_groups` | validates a workflow's requested group is real before anything is created |
| `POST /orgs/{org}/actions/runners/generate-jitconfig` | `app/runners.py::start_runner` | provisions one ephemeral runner; requires a real `runner_group_id`, which is why the lookup above happens first |
| `GET /orgs/{org}/actions/runners` | `app/runners.py::reconcile_offline_runners` | finds our offline registrations with no matching container |
| `DELETE /orgs/{org}/actions/runners/{id}` | `app/runners.py::reconcile_offline_runners` | removes them |

Group and label resolution is entirely label-based because GitHub does not
expose the requested runner group in the `workflow_job` webhook at any point
- see `docs/adr/0002-runner-group-routing.md`.

Use the App's own webhook rather than a separate organisation webhook: an App
has one webhook URL and secret that fires for every repository it is installed
on, so installation scope doubles as webhook scope. Rationale in
`docs/adr/0001-bootstrap-runtime-architecture.md` §F.

## 2. Install the App

Install it on the organisation, scoped to the repositories that should be able
to request dynamic runners. Note the **installation ID** — it is the numeric id
in the URL after installing (`.../installations/<id>`).

## 3. Create the runner group

Organisation settings → Actions → Runner groups → New runner group, name it
`winfo-rg`, restrict it to the intended repositories.

No further GitHub-side step is required. Application workflows only ever
need `runs-on: [self-hosted, winfo-runner]` - no `group:` key at all -
because the controller resolves the target group itself: it asks GitHub
which group is `default: true` (`GET /orgs/{org}/actions/runner-groups`,
cached 60s - `app.runners.known_runner_groups`) and places the runner there,
matching exactly what GitHub's own group-less `runs-on` matching looks at.
Whichever group is already the organisation's default (freshly created orgs
default to a group literally named "Default") works with no config change;
mark `winfo-rg` as default instead only if you specifically want *it* to be
the implicit target. See `docs/CONFIGURATION.md`.

The controller never creates this group itself - runner groups are a GitHub
access-control boundary it only ever reads from
(`GET /orgs/{org}/actions/runner-groups`), never writes to.

## 4. Actions repository secrets

Set these five on the repository that runs `deploy.yml`:

| Secret | Value |
|---|---|
| `CONTROLLER_GITHUB_APP_ID` | the App ID |
| `CONTROLLER_GITHUB_APP_INSTALLATION_ID` | the installation ID from step 2 |
| `CONTROLLER_GITHUB_APP_PRIVATE_KEY` | full contents of the App's generated `.pem`, including the BEGIN/END lines |
| `CONTROLLER_WEBHOOK_SECRET` | the webhook secret from step 1 |
| `CONTROLLER_DATABASE_PASSWORD` | a fresh random password for the platform's PostgreSQL |
| `CONTROLLER_ADMIN_API_TOKEN` | a fresh random token; gates every mutating API route |

Generate the last three with `openssl rand -hex 32`. Do not reuse values
between them.

## 5. What `deploy.yml` does with them

- `CONTROLLER_GITHUB_APP_PRIVATE_KEY` → `infra/docker/secrets/github-app.pem`,
  `chmod 600`, mounted read-only at `/run/secrets/github-app.pem`.
- the rest → upserted into `infra/docker/.env` (`chmod 600`) by
  `infra/scripts/render-env.sh`, which reads values from the process
  environment rather than argv so they never appear in `ps` output.
- Both paths are excluded from the deploy rsync, so redeploying never
  overwrites live secrets with a stale checkout.

Secrets are never echoed to the workflow log, never passed as Docker build
args, never written into an image, never stored in PostgreSQL, and never
returned by any API route. `/api/config` exposes credential *names* and mount
points only. Server-side redaction (`app/redact.py`) strips PEM blocks,
`gh?_`/`github_pat_` tokens, AWS key ids, JWTs and hex signatures from logs and
API responses.

## 6. Verify

After `deploy.yml` succeeds:

```bash
curl -fsS http://127.0.0.1:8889/healthz | jq .
curl -fsS http://127.0.0.1:8889/api/status | jq '.github_app, .database, .config.loaded'
```

`github_app.connected` must be `true`. If it is `false`, the reported error
name distinguishes the cases: a `ConfigError` means App ID / installation ID /
key path is wrong; an `HTTPError` means GitHub rejected the credentials.

Then send a test delivery from the App's **Advanced** tab and confirm a 2xx.
A 401 means `CONTROLLER_WEBHOOK_SECRET` and the App's webhook secret differ.
