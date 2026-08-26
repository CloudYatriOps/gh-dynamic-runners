# Deployment

Deployment is a GitHub Actions workflow, not a manual SSH session. See
`docs/adr/0001-bootstrap-runtime-architecture.md` for why: the existing
static self-hosted runner on `winfodevops01` (`[self-hosted, linux,
oci-bootstrap]`) is the deployment mechanism, triggered by
`.github/workflows/deploy.yml`. Neither Claude nor a developer needs SSH
access to `winfodevops01` for any of this.

## One-time setup

1. Create and install the GitHub App, and set the six repository secrets —
   full instructions with exact permissions in **`docs/GITHUB_APP.md`**.
2. Create the runner groups you intend to use in GitHub, granting the relevant
   repositories access. Group *names* are a GitHub access-control concern; the
   controller needs no knowledge of them.
3. Build the runner image once: run `.github/workflows/build-runner-images.yml`.
   It pushes to `ghcr.io/<org>/gh-runner-base` (private, inheriting this
   repository's visibility) and reports the image size in the job summary.
4. Confirm the existing bootstrap runner is online (`[self-hosted, linux,
   oci-bootstrap]`) — it is what `deploy.yml` runs on.

## Deploying

Push to `main` touching `backend/`, `frontend/`, `runner/image/`, `config/`, or
`infra/`, or trigger `.github/workflows/deploy.yml` via `workflow_dispatch`.
The workflow is idempotent — first run creates, later runs update:

1. Verifies all six required secrets are set (fails early and names the
   missing one rather than half-deploying).
2. Syncs the repository to `/opt/winfo-github-dynamic-runners`, excluding the
   live `infra/docker/.env`, `infra/docker/secrets/`, `infra/docker/logs/` and
   `config/runners.yml` — a redeploy never clobbers provisioned secrets,
   operator-edited runner config, or persisted logs.
3. Writes `infra/docker/secrets/github-app.pem` (0600) and upserts
   `infra/docker/.env` (0600) via `infra/scripts/render-env.sh`. Values are
   passed through the environment, never argv, and never printed.
4. Validates `docker compose config` and that `config/runners.yml` parses.
5. Starts PostgreSQL alone and waits for its healthcheck.
6. Builds and starts the controller and frontend. The controller runs
   forward-only migrations at startup.
7. Polls `/healthz` and writes a deployment summary (commit, health, schema
   version, Docker availability).

Nothing in the workflow deletes a volume, drops a schema, or prunes Docker
resources.

Install the NGINX server block from `infra/nginx/`, replace the hostname and
configure TLS. Then create the GitHub App's webhook (see
`docs/PREREQUISITES.md`).

Run `.github/workflows/e2e-dynamic-runner.yml` - `runs-on: [self-hosted,
winfo-runner]`, the real production workflow shape - and confirm the
temporary runner appears in `winfo-rg` and disappears after completion.
`e2e-second-group.yml` proves the multi-group mechanism for whenever a
second group is actually added; it doesn't need to pass for this deploy.
See `docs/CONFIGURATION.md`.

## Remote discovery (no SSH)

`.github/workflows/remote-discovery.yml` runs
`infra/scripts/discover-runtime-host.sh` on the same bootstrap runner and
uploads the output as a workflow artifact — Docker/Compose versions,
existing containers/images/volumes/networks, listening ports, disk/memory,
and which credential directories are present under `/home/oci`. Read-only;
nothing is modified. Trigger it manually from the Actions tab whenever you
need current state without touching the host directly.
