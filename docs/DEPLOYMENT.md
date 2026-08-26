# Deployment

Deployment is a GitHub Actions workflow, not a manual SSH session. See
`docs/adr/0001-bootstrap-runtime-architecture.md` for why: the existing
static self-hosted runner on `winfodevops01` (`[self-hosted, linux,
oci-bootstrap]`) is the deployment mechanism, triggered by
`.github/workflows/deploy.yml`. Neither Claude nor a developer needs SSH
access to `winfodevops01` for any of this.

## One-time setup

1. Create the GitHub App per `docs/PREREQUISITES.md` and record its App ID,
   installation ID, and private key.
2. Generate a webhook secret: `./infra/scripts/create-webhook-secret.sh`.
3. Add four repository secrets (Settings → Secrets and variables → Actions):

   | Secret | Value |
   |---|---|
   | `CONTROLLER_GITHUB_APP_PRIVATE_KEY` | full contents of the App's `.pem` |
   | `CONTROLLER_GITHUB_APP_ID` | the App ID |
   | `CONTROLLER_GITHUB_APP_INSTALLATION_ID` | the installation ID |
   | `CONTROLLER_WEBHOOK_SECRET` | output of step 2 |

4. Confirm the existing bootstrap runner is online (`[self-hosted, linux,
   oci-bootstrap]`) — it's what `deploy.yml` runs on.

## Deploying

Push to `main` with changes under `backend/controller/`, `runner/image/`,
`infra/docker/docker-compose.yml` or `infra/scripts/`, or trigger
`.github/workflows/deploy.yml` manually via `workflow_dispatch`. The workflow:

1. Syncs the repository to `/opt/winfo-github-dynamic-runners` on
   `winfodevops01` (excluding the live `infra/docker/.env`,
   `infra/docker/logs/`, and `infra/docker/secrets/` — a redeploy never
   clobbers already-provisioned secrets or persisted logs).
2. Writes `infra/docker/secrets/github-app.pem` and upserts
   `infra/docker/.env` from the four repository secrets above, via
   `infra/scripts/render-env.sh` (never printed to the workflow log).
3. Builds the runner images (`infra/scripts/build-images.sh`).
4. Runs `docker compose -f infra/docker/docker-compose.yml up -d --build`.
5. Verifies `GET /healthz`.

Install the NGINX server block from `infra/nginx/`, replace the hostname and
configure TLS. Then create the GitHub App's webhook (see
`docs/PREREQUISITES.md`).

Run one workflow from each file in `examples/` and confirm that the temporary
runner appears in the requested group and disappears after completion.

## Remote discovery (no SSH)

`.github/workflows/remote-discovery.yml` runs
`infra/scripts/discover-runtime-host.sh` on the same bootstrap runner and
uploads the output as a workflow artifact — Docker/Compose versions,
existing containers/images/volumes/networks, listening ports, disk/memory,
and which credential directories are present under `/home/oci`. Read-only;
nothing is modified. Trigger it manually from the Actions tab whenever you
need current state without touching the host directly.
