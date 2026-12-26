# Deploying Dynamic Runners

This is the only installation guide for this repository. It takes you from a fork to a running installation on your own server, and covers upgrades, rollback, backup, restore and key rotation. Other documents in `docs/` are references and link back here.

## 1. What Dynamic Runners is

Dynamic Runners is a self-hosted control plane for GitHub Actions. It polls GitHub for queued jobs that ask for one of your configured capability tags, starts one single-use runner container per job on your Docker host, registers it with GitHub using a just-in-time configuration, and removes it when the job ends. An operator console shows runners, executions, configuration, users, cleanup and an audit trail.

Nothing is pushed to the controller: there are no inbound webhooks, so the server needs no inbound access from GitHub. It needs outbound HTTPS to GitHub and to the GitHub container registry, and inbound HTTPS from the people who use the console.

## 2. Architecture

Three containers run on one host from a single Docker Compose project:

| Service | Image | Role |
|---|---|---|
| `caddy` | `caddy:2.8-alpine` | The only service with published ports (80 and 443). Serves the console, proxies `/api/` and `/healthz` to the controller, and obtains and renews a TLS certificate from Let's Encrypt. |
| `controller` | `ghcr.io/<owner>/<repository>-controller@sha256:…` | The control plane. Listens only on the Compose network. Holds the Docker socket so it can create runner containers. |
| `postgres` | `postgres:17-alpine` | State: executions, users, sessions, profiles, credentials, audit trail. Listens only on the Compose network. |

Runner containers are created by the controller from `ghcr.io/<owner>/<repository>-runner@sha256:…`. They do not get the Docker socket or the controller's GitHub token unless a profile explicitly opts in.

Two GitHub Actions workflows manage the installation:

- **Build** (`.github/workflows/build.yml`) validates, builds both images, and on `main` publishes them to your fork's GHCR namespace with a build manifest. It never deploys.
- **Deploy** (`.github/workflows/deploy.yml`) runs in the protected `production` environment. It runs **automatically** via `workflow_run` when `Build` succeeds after a push/merge to `main` (if `DEPLOY_HOST` is set and `AUTO_DEPLOY` is not `false`), and can also be started manually with `workflow_dispatch` for rollbacks or smoke tests. It checks the manifest and installs those exact image digests on your server over SSH (or via `host-runner` mode).

## 3. Supported server

| Requirement | Value |
|---|---|
| Operating system | Any `x86_64` Linux distribution with Docker Engine 24+ and Compose v2 already installed (Ubuntu, Debian, Oracle Linux / OEL, RHEL, Rocky, AlmaLinux, Fedora, Amazon Linux, etc.). If Docker is missing, the deploy script auto-installs it on Ubuntu 22.04/24.04, Debian, Oracle Linux, RHEL, CentOS, Rocky, AlmaLinux, and Fedora. |
| CPU architecture | x86_64 (amd64). The images are built for `linux/amd64` only. |
| CPU and memory | 2 vCPUs and 4 GB RAM for the control plane. Add roughly 1 vCPU and 2 GB per concurrent runner you intend to allow (`max_runners_total`). The deploy script refuses hosts with less than 4 GB. |
| Disk | 40 GB with at least 15 GB free under the deployment directory. Runner images are several GB each, and execution logs accumulate. |
| Docker | Docker Engine 24 or newer with the Compose plugin. If Docker is missing, the deploy script installs it from Docker's apt repository (`download.docker.com`). |
| SSH | A Linux user the Deploy workflow can reach with a key, with passwordless `sudo` (`NOPASSWD`). |
| Inbound ports | 22 (from where you run deployments, or from GitHub's runner ranges if you use GitHub-hosted runners), 80 and 443 from anywhere that needs the console. Port 80 is needed for the Let's Encrypt HTTP challenge. |
| Outbound | 443 to `api.github.com`, `github.com`, `ghcr.io`, `pkg-containers.githubusercontent.com`, `acme-v02.api.letsencrypt.org`, `download.docker.com`, and Ubuntu's apt mirrors. |
| DNS | An A or AAAA record for your chosen domain pointing at the server's public address, created before the first deployment. |

The host is a dedicated runner-management host. Do not run other workloads on it: the controller holds the Docker socket, which is equivalent to root on the host.

## 4. Before you start

You need:

- A GitHub account or organization that will own the fork and the GitHub App.
- Admin rights on the organization or repositories where jobs will run (to install the App and to create runner groups).
- The server from section 3, and the ability to create a DNS record.

## 5. Fork the repository

1. Click **Fork** on this repository and fork it into your account or organization.
2. Keep the fork private unless you intend to make the images public: GHCR packages inherit the fork's visibility.
3. Clone it locally if you want to inspect files, but nothing in this guide requires editing code.

Everything the workflows need is derived from the fork: the image names are `ghcr.io/<owner>/<repository>-controller` and `ghcr.io/<owner>/<repository>-runner`, lower-cased.

## 6. Create the GitHub App

The controller authenticates to GitHub only as a GitHub App. There is no personal access token in the product.

You can automate App creation with the zero-dependency manifest script (`infra/scripts/create-github-app.py`), or follow the manual steps below:

```bash
python3 infra/scripts/create-github-app.py \
  --org <your-org> \
  --app-url https://<APP_DOMAIN> \
  --repo <your-org>/<your-repo> \
  --set-gh-secrets
```

Manual steps:

1. Open **Settings → Developer settings → GitHub Apps → New GitHub App** for the organization that owns the repositories whose jobs you want to run.
2. **GitHub App name**: any unique name, for example `dynamic-runners-<org>`.
3. **Homepage URL**: your console URL, `https://<APP_DOMAIN>`.
4. **Webhook**: untick **Active**. The product polls; it does not receive webhooks.
5. Set the permissions in the next section. Leave everything else at **No access**.
6. **Where can this GitHub App be installed?**: **Only on this account**.
7. Click **Create GitHub App**. Note the **App ID** shown at the top of the app's page; it becomes the `GH_APP_ID` variable.

### 6.1 Permissions

These are the minimum permissions for the endpoints the controller calls. They are taken from GitHub's permissions reference, <https://docs.github.com/en/rest/overview/permissions-required-for-github-apps>, section "Organization permissions for Self-hosted runners" and "Repository permissions for Actions" and "Metadata".

| Scope | Permission | Access | Why |
|---|---|---|---|
| Organization | **Self-hosted runners** | Read and write | `GET /orgs/{org}/actions/runner-groups` (read) to validate the runner group; `POST /orgs/{org}/actions/runners/generate-jitconfig` (write) to register each runner; `GET /orgs/{org}/actions/runners` (read) to see which runners are busy before cleanup; `DELETE /orgs/{org}/actions/runners/{id}` (write) to remove registrations whose container is gone. |
| Repository | **Actions** | Read-only | `GET /repos/{owner}/{repo}/actions/runs` and `GET /repos/{owner}/{repo}/actions/runs/{run_id}/jobs` to find queued jobs. |
| Repository | **Contents** | Read-only | Only for Release management. `GET /repos/{owner}/{repo}/contents/_env/{env}.yaml` reads which version each environment declares in the deploy repository, and `GET /repos/{owner}/{repo}/commits` and `.../compare` describe the commits. Without it every environment shows "No data reported" and the Releases page marks Kubernetes as Degraded with the reason. Skip it if you do not use the Releases pages. |
| Repository | **Actions** | Read and write | Only to start deployments: `POST /repos/{owner}/{repo}/actions/workflows/{file}/dispatches` on the application's source repository. Read-only is enough for runners alone. |
| Repository | **Pull requests** | Read-only | Only for the Activity tab (`GET /repos/{owner}/{repo}/pulls`). Skip if you do not use the Activity tab. |
| Repository | **Metadata** | Read-only | Set automatically; needed for `GET /installation/repositories` and `GET /orgs/{org}/repos`, which list the repositories the installation can see. |

No other permission is required. Do not grant **Administration**. After changing a permission, the organization owner must accept the update under Settings, GitHub Apps, the app's installation, or the old permissions stay in force. The App must also be installed on every deploy repository it should read.

The App must be installed on an **organization**, because runner registration (`/orgs/{org}/actions/runners/...`) is an organization endpoint. Personal accounts have no runner groups.

### 6.2 Private key

1. On the app's page, under **Private keys**, click **Generate a private key**. A `.pem` file downloads. GitHub keeps only the public half, so store this file securely; it is the `GH_APP_PRIVATE_KEY` secret.
2. The file is in PKCS#1 format (`-----BEGIN RSA PRIVATE KEY-----`). Keep it as it is.

GitHub's reference for keys and rotation: <https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/managing-private-keys-for-github-apps>.

### 6.3 Install the App

1. On the app's page, click **Install App**, then **Install** next to your organization.
2. Choose **All repositories**, or **Only select repositories** and pick the repositories whose jobs should run on dynamic runners. The controller polls only repositories the installation can see.
3. After installation you land on `https://github.com/organizations/<org>/settings/installations/<number>`. That number is the **installation ID**; it becomes `GH_APP_INSTALLATION_ID`. (You can also list installations with `GET /app/installations` using a JWT for the App.)

Reference: <https://docs.github.com/en/apps/using-github-apps/installing-your-own-github-app>.

### 6.4 Runner group

Create a runner group in the organization under **Settings → Actions → Runner groups**, or use `Default`. Give the repositories that will use dynamic runners access to the group. Put the group name in the `RUNNER_GROUP` variable (section 8). The controller never creates groups; it refuses to start a runner for a group GitHub does not report.

## 7. Prepare the server

On the server, as a user with `sudo`:

```bash
sudo adduser --disabled-password --gecos "" deploy
echo 'deploy ALL=(ALL) NOPASSWD:ALL' | sudo tee /etc/sudoers.d/deploy
sudo chmod 440 /etc/sudoers.d/deploy
sudo install -d -m 700 -o deploy -g deploy /home/deploy/.ssh
```

On your workstation, create a key pair for deployments and record the server's host key:

```bash
ssh-keygen -t ed25519 -f dynamic-runners-deploy -N "" -C "dynamic-runners deploy"
ssh-keyscan -p 22 <server-hostname-or-ip> > dynamic-runners-known-hosts
```

Append `dynamic-runners-deploy.pub` to `/home/deploy/.ssh/authorized_keys` on the server (mode 600, owned by `deploy`). The private key file becomes `DEPLOY_SSH_PRIVATE_KEY`; the `known_hosts` line becomes `DEPLOY_KNOWN_HOSTS`. If you use a port other than 22, `ssh-keyscan -p <port>` writes the entry in the `[host]:port` form the workflow expects.

Open the firewall:

```bash
sudo ufw allow 22/tcp
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw enable
```

Create the DNS record for `APP_DOMAIN` now. The Deploy workflow checks that it resolves before touching the server.

You do not need to install Docker by hand. The deploy script installs Docker Engine and the Compose plugin from Docker's repository when they are absent.

## 8. Repository secrets and variables

Set these in the fork under **Settings → Secrets and variables → Actions**. Names are exact. Nothing else is required; everything the server needs beyond this list (database password, admin API token, encryption key) is generated on the server at first deployment and kept there.

| Name | Kind | Required | Format | How to get it | Used by |
|---|---|---|---|---|---|
| `DEPLOY_SSH_PRIVATE_KEY` | Secret | Yes | Full PEM private key, multi-line | `ssh-keygen` in section 7 | Deploy |
| `DEPLOY_KNOWN_HOSTS` | Secret | Yes | One or more `known_hosts` lines | `ssh-keyscan` in section 7 | Deploy |
| `GH_APP_PRIVATE_KEY` | Secret | Yes | Full PEM, `-----BEGIN RSA PRIVATE KEY-----` | Section 6.2 | Deploy (delivered to the server, mode 400, owned by the controller user) |
| `INITIAL_ADMIN_PASSWORD` | Secret | Yes | At least 12 characters, no single quote, no line break | Choose one; you must change it at first sign-in | Deploy (becomes the first `admin` user if no administrator exists) |
| `DEPLOY_HOST` | Variable | Yes | Hostname or IPv4 address | Your server | Deploy |
| `DEPLOY_USER` | Variable | Yes | Linux user name, for example `deploy` | Section 7 | Deploy |
| `DEPLOY_PORT` | Variable | No | SSH port; defaults to `22` | Your server | Deploy |
| `DEPLOY_PATH` | Variable | Yes | Absolute path, for example `/opt/gh-dynamic-runners` | Your choice; created if missing | Deploy |
| `APP_DOMAIN` | Variable | Yes | Lower-case DNS name, for example `runners.example.com` | Section 7 | Deploy |
| `ACME_EMAIL` | Variable | Yes | Email address | Receives Let's Encrypt expiry notices; also the first admin's email | Deploy |
| `GH_APP_ID` | Variable | Yes | Integer | Section 6, App ID | Deploy |
| `GH_APP_INSTALLATION_ID` | Variable | Yes | Integer | Section 6.3 | Deploy |
| `RUNNER_GROUP` | Variable | No | Runner group name; defaults to `Default` | Section 6.4 | Deploy |
| `DEPLOY_MODE` | Variable | No | `ssh` (default) or `host-runner` | Selects which job auto-deploys on merge to `main` | Deploy |
| `AUTO_DEPLOY` | Variable | No | `true` (default) or `false` | Set `false` to disable automatic deployment after `Build` on `main` | Deploy |

`GITHUB_TOKEN` is provided by GitHub Actions to every run and is used for GHCR. No registry token is needed.

Security notes:

- Secrets are passed to the server over SSH as the standard input of a command, never as command arguments, so they do not appear in process listings.
- The Deploy workflow writes `.deploy.env` and `.app-key.pem` into `DEPLOY_PATH` with mode 600 and deletes both when the script finishes, whether it succeeded or failed.
- Values generated on the server live in `<DEPLOY_PATH>/state/secrets.env` (mode 600, root). Back this file up (section 15).

## 9. Protected environment

Deploy runs its job in the GitHub Environment named `production`. Create it and require a reviewer so that starting the workflow is not enough to deploy:

1. **Settings → Environments → New environment**, name `production`.
2. Tick **Required reviewers** and add the people who may approve a deployment.
3. Optionally restrict **Deployment branches** to `main`.

When Deploy is started it waits at **Review deployments** until a reviewer approves. Without this environment configured, GitHub creates it on first use with no protection, so set it up before the first run.

## 10. Build

Build runs on every pull request and on every push to `main`. On a pull request it validates and builds but publishes nothing. On `main` it also pushes both images to GHCR, verifies the registry serves the digests, and uploads a `build-manifest` artifact.

You can also start it by hand from **Actions → Build → Run workflow** and tick **publish** to publish from another branch.

What Build checks before publishing:

- Lint (`ruff`), workflow lint (`actionlint`), unit tests, security tests, and migration tests against a real PostgreSQL 17 service. Skipped tests fail the run.
- The deployment bundle renders and `docker compose config` accepts it with the deployment variables set.
- The controller image compiles its application and runs as uid 10001; the runner image runs as a non-root user and has its tools.

When it finishes, the run summary shows the two image references with digests and the run ID to pass to Deploy. To inspect a published image: **Packages** on the fork's page, or

```bash
docker buildx imagetools inspect ghcr.io/<owner>/<repository>-controller:sha-<commit>
```

## 11. Deploy

**Automatic deployment on merge to `main`:** When a pull request is merged into `main`, `Build` publishes new immutable image digests and `Deploy` runs automatically via `workflow_run` (provided `DEPLOY_HOST` is set and `AUTO_DEPLOY` is not `false`). If the `production` environment has required reviewers, GitHub pauses at **Review deployments** for approval.

**Manual deployment (or rollback / smoke test):**

1. **Actions → Deploy → Run workflow**.
2. **build_run_id**: the run ID from the Build summary (also the number in the Build run's URL).
3. Optional **e2e_label**: a capability tag of one of your profiles (`dynamic-runner` for the default profile). When set, after the deployment a smoke job is queued with that tag and must run on a dynamic runner.
4. Click **Run workflow**, then approve it under **Review deployments**.

What Deploy does, in order:

1. Validates every secret and variable, including that `APP_DOMAIN` resolves.
2. Confirms the Build run belongs to this fork, is the `build.yml` workflow, succeeded, and was a `push` or manual run; downloads its manifest; checks the manifest's repository, run ID, commit and digest formats.
3. Checks out the exact commit the images were built from, so the console files and scripts match the controller image.
4. Writes the SSH key and the pinned host key; `StrictHostKeyChecking` stays on.
5. Sends the bundle (`docker-compose.yml`, `Caddyfile`, `runners.template.yml`, the console files, `remote-deploy.sh`) to `DEPLOY_PATH`.
6. Sends the configuration and the App private key, then runs `remote-deploy.sh` with `sudo` on the server. The script:
   - checks the host against section 3 and installs Docker if needed;
   - generates `state/secrets.env` once (database password, admin API token, `APP_MASTER_KEY`) and never regenerates it;
   - logs in to GHCR with the workflow's short-lived token, pulls the two images **by digest**, logs out and deletes the temporary Docker config;
   - if a database is already running, takes a `pg_dump` into `backups/` before changing anything (the last ten are kept);
   - renders `config/runners.yml` and `.env`, starts PostgreSQL, then the controller (which applies migrations on start) and Caddy;
   - waits until `/healthz` reports `ok`, and appends a line to `state/deployments.log`.
7. From the workflow runner, fetches `https://<APP_DOMAIN>/healthz` until it reports `ok`.

Nothing is built on the server. The Compose file has no `build:` entries and uses `pull_policy: never`, so the only images that can run are the ones Deploy pulled.

### 11.1 Runner image pulls after deployment

The runner image is pulled onto the host during Deploy while the workflow's token is valid. The controller uses that local image and never needs registry credentials; it contacts the registry only if the image is missing. Do not run `docker image prune -a` on the host; if you do, run Deploy again to restore the image.

## 12. First sign-in

1. Open `https://<APP_DOMAIN>`. The certificate is issued on first request; if the browser reports an error in the first minute, wait and reload.
2. Sign in as `admin` with `INITIAL_ADMIN_PASSWORD`.
3. You are required to choose a new password before anything else works. Do so. The initial password is then no longer valid.
4. Under **Users**, create accounts for other operators. Email delivery is optional and can be configured in the console under **Configuration → Platform** (Microsoft Graph or SMTP) or via `SMTP_*` in `<DEPLOY_PATH>/.env`; without it, you hand new users a temporary password.

If `INITIAL_ADMIN_PASSWORD` is changed later and redeployed, nothing happens: the seed runs only when no administrator exists.

## 13. Verify runner provisioning

1. **Dashboard** should show Operational, GitHub App connected, database connected and migrated, Docker available.
2. **Configuration → Profiles** shows the `base` profile with tag `dynamic-runner`, host Docker off, controller token off. Add tags or profiles here; the controller only starts runners for tags configured on an active profile.
3. In a repository the App is installed on, run a workflow with:

   ```yaml
   runs-on: [self-hosted, dynamic-runner]
   ```

   A job that asks for a tag no profile has, or tags from two profiles, is left queued and shown on the Dashboard as rejected; nothing starts.
4. **Runners** shows the container while the job runs; **Executions** keeps the record and the log afterwards.

The same check runs automatically when Deploy is started with `e2e_label`.

## 14. Upgrade

1. Merge or push the change to `main`; Build publishes new images.
2. Run Deploy with the new Build run ID and approve it.

Data is preserved: the PostgreSQL volume, the controller log volume, Caddy's certificates and `state/secrets.env` are untouched. Migrations are additive and run when the new controller starts. Running runner containers are not removed by a deployment.

## 15. Rollback

Run Deploy with the run ID of the previous successful Build. The previous image digests are pulled and started. Migrations are not reverted; every controller version runs against a newer schema. If a migration itself failed, `/healthz` reports `degraded` with the schema version it has and expects, and Deploy fails rather than reporting success.

## 16. Backup

Everything that matters is under `DEPLOY_PATH` and in two named Docker volumes.

| What | Where | How |
|---|---|---|
| Database | volume `gh-dynamic-runners-postgres-data` | `docker exec gh-dynamic-runners-postgres pg_dump -U runners -Fc runners > runners-$(date -u +%F).dump`. Deploy also writes one to `<DEPLOY_PATH>/backups/` before each upgrade. |
| Encryption key and generated secrets | `<DEPLOY_PATH>/state/secrets.env` | Copy it somewhere offline. Without `APP_MASTER_KEY` the credential contents in the database are unrecoverable. |
| App private key | `<DEPLOY_PATH>/secrets/github-app.pem` | Also in the `GH_APP_PRIVATE_KEY` secret. |
| Certificates | `<DEPLOY_PATH>/caddy-data` | Optional; Caddy re-issues them. |
| Execution logs | volume `gh-dynamic-runners-controller-logs` | Optional. |

Credential contents in the database are stored encrypted (AES-256-GCM, keys derived from `APP_MASTER_KEY`), so a database dump alone does not expose them. Store the dump and `secrets.env` separately.

## 17. Restore

On a fresh server, after sections 7 to 9:

1. Create `<DEPLOY_PATH>/state/` (mode 700) and put the saved `secrets.env` in it (mode 600) **before** running Deploy. If it is present, the script uses it instead of generating new values.
2. Run Deploy. The controller starts with an empty database and seeds `admin`.
3. Restore the dump:

   ```bash
   docker compose --project-directory <DEPLOY_PATH> -f docker-compose.yml stop controller
   docker exec -i gh-dynamic-runners-postgres pg_restore -U runners -d runners --clean --if-exists < runners-<date>.dump
   docker compose --project-directory <DEPLOY_PATH> -f docker-compose.yml start controller
   ```

4. Sign in with an account from the restored database.

## 18. Rotate the GitHub App private key

1. On the App's page, **Generate a private key** (GitHub allows several keys at once).
2. Replace the `GH_APP_PRIVATE_KEY` secret with the new file.
3. Run Deploy with the current Build run ID. The new key is installed and the controller restarts.
4. Delete the old key on the App's page.

## 19. The application encryption key

`APP_MASTER_KEY` is generated once by the deploy script (`openssl rand -base64 32`) and stored in `state/secrets.env`. It is never regenerated and never leaves the server. The controller refuses to store credential content without it and refuses to use content it cannot decrypt.

To rotate it: export every credential's content from the console, delete the credentials, replace the value in `secrets.env`, restart the controller, and re-enter the contents. There is no automatic re-encryption.

If the key is lost: database rows with encrypted content become unreadable, and runners that need those credentials fail cleanly with `missing_required_credentials`. Re-enter the contents after replacing the key.

## 20. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Deploy fails at **Validate configuration** with a list of names | Set the missing secrets or variables from section 8. |
| `APP_DOMAIN ... does not resolve` | Create the DNS record and wait for propagation. |
| `DEPLOY_KNOWN_HOSTS has no entry for ...` | Re-run `ssh-keyscan` with the right host and port form. |
| `SSH ... failed or ... does not have passwordless sudo` | Check `authorized_keys`, the firewall, and `/etc/sudoers.d/deploy`. |
| `Run ... has no build-manifest artifact` | The Build run was a pull-request run. Use a run from `main` or a manual run with **publish** ticked. |
| `port 80 is already in use` | Another web server runs on the host. This host must be dedicated. |
| `the controller did not report healthy` | The script prints the controller log with secrets redacted. Common causes: wrong App ID or installation ID (`github_app.connected: false`), or a migration failure (`/healthz` shows `schema_version` below `expected_schema_version`). |
| Browser shows a certificate error | Caddy is still obtaining the certificate, or port 80 is blocked, or DNS points elsewhere. Check `docker logs gh-dynamic-runners-proxy`. |
| Jobs stay queued | The job's labels do not match an active profile's tags, the runner group has no access to the repository, provisioning is paused on the Dashboard, or capacity is reached. **Dashboard** lists rejected jobs with the reason. |
| Runner starts then exits immediately | The runner group in `RUNNER_GROUP` does not exist or the App lacks **Self-hosted runners: write**. Check **Executions** for the exit code. |
| `Too many failed sign-in attempts` | Five failures from one address for one account within 15 minutes. Wait, or sign in from another address. |

Useful commands on the server:

```bash
cd <DEPLOY_PATH>
docker compose -f docker-compose.yml ps
docker compose -f docker-compose.yml logs --tail 200 controller
docker exec gh-dynamic-runners-controller python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:8080/healthz').read().decode())"
cat state/deployments.log
```

## 21. Security considerations

- The controller holds the Docker socket; anyone who can change profiles in the console can give a runner the socket too. Keep the console's admin role to a few people, and keep the host dedicated.
- Runners have passwordless `sudo` inside their own container, like GitHub-hosted runners. They are ephemeral and are removed after the job.
- Credential files mounted from the host (`<DEPLOY_PATH>/host-home/...`) are visible to every job of a profile that lists them. Use profile-specific credentials.
- The console is served only over HTTPS by Caddy. Sessions are HttpOnly cookies and expire after one hour. State-changing requests need a header a cross-site page cannot set.
- `/healthz` is unauthenticated and returns status, version and whether the database, Docker and the GitHub App are reachable, nothing else.
- Password reset by email needs SMTP settings in `<DEPLOY_PATH>/.env` (`SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_USE_TLS`); restart the controller after editing. Without them, administrators set temporary passwords.

## 22. Uninstall

```bash
cd <DEPLOY_PATH>
docker compose -f docker-compose.yml down
```

This stops the three services and keeps the data. To delete the data as well, remove the two named volumes (`gh-dynamic-runners-postgres-data`, `gh-dynamic-runners-controller-logs`) and the deployment directory, and delete `state/secrets.env` only once you are sure no backup needs its key. Uninstall the GitHub App from the organization to revoke its access, and delete the runner group if nothing else uses it.

## 23. Adopting a host that already runs Dynamic Runners

Use this path when the host already runs an older Dynamic Runners stack, sits behind a load balancer that terminates TLS, and cannot be reached by a GitHub-hosted runner. It is not the standard installation; sections 1 to 22 remain the supported route for a fresh server.

What it does, and what it never does:

- It runs **on the host**, in the repository's self-hosted runner labelled `Actions`, so the job's own `GITHUB_TOKEN` pulls the controller image by digest and no SSH is involved. It does not pull the runner image (existing profiles keep the image they already use, and the host may have little free disk); to switch a profile to the new runner image, pull the digest shown in the Build summary on the host yourself, then edit the profile's image in the console.
- It takes a `pg_dump` of the existing database first and stops if the dump is empty.
- It stops and **renames** the existing `gh-dynamic-runners-controller` and `gh-dynamic-runners-frontend` containers to `<name>-previous-<timestamp>` and sets them not to restart. It removes no container, image or volume, and touches no other container on the host.
- It leaves the existing PostgreSQL container and volume exactly as they are. The new controller joins the network the database is on and migrates the schema forward on start.
- It carries over the existing `.env` values it knows about (GitHub App ids, database credentials, admin API token, release settings), the existing App private key, the runner configuration, the execution logs directory and the credential host path.
- It starts the new controller and a plain-HTTP Caddy proxy on `PROXY_HTTP_PORT` for the load balancer, with cookies forced `Secure` and the load balancer's hop counted when working out the client address for sign-in limits.
- If the new controller is not healthy within three minutes, it stops the new containers and starts the renamed ones again. The database is only ever migrated forward; the dump taken first is the rollback for data.

Repository variables for this mode. `APP_DOMAIN` and `ADOPT_ROOT` must be set; every other value has a default or is derived from `ADOPT_ROOT`, and a repository variable of the same name overrides it. Check the defaults against your host before the first run.

| Name | Required | Default | Value |
|---|---|---|---|
| `APP_DOMAIN` | Yes | none | The public name of this installation. Deploy checks `https://<APP_DOMAIN>/healthz` afterwards. |
| `DEPLOY_PATH` | No | `/opt/gh-dynamic-runners` | A new directory for this version. Do not reuse the old directory. |
| `ADOPT_ROOT` | Yes | none | The old deployment's root directory containing `config/runners.yml` and `infra/docker`. |
| `ADOPT_ENV_FILE` | No | `<ADOPT_ROOT>/infra/docker/.env` | The old stack's `.env` file. Only the known keys are read; secrets are never printed. |
| `ADOPT_APP_KEY` | No | `<ADOPT_ROOT>/infra/docker/secrets/github-app.pem` | Path to the existing GitHub App private key file. |
| `ADOPT_NETWORK` | No | `docker_default` | The Docker network the existing database container is attached to. |
| `ADOPT_DB_CONTAINER` | No | `gh-dynamic-runners-postgres` | The running database container's name. |
| `PROXY_HTTP_PORT` | No | `8888` | The host port the load balancer forwards to. |

Run **Actions, Deploy, Run workflow** with `mode` set to `host-runner` and the Build run ID, then approve it in the `production` environment.

To go back to the previous version after a successful deployment, stop the new controller and proxy (`docker stop gh-dynamic-runners-controller gh-dynamic-runners-proxy`), rename the two `-previous-` containers back, and start them. If the schema was migrated, the previous controller still runs against it, because migrations are additive.

Known limits of this path: it has been exercised in CI against a simulated stack (a stand-in database, old containers and an unrelated container) and not on a customer host; the proxy listens on plain HTTP on every interface, so restrict the port to the load balancer with the host firewall; and the host still carries the controller's Docker socket alongside other workloads.
