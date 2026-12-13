# Dynamic Runners

A self-hosted control plane for GitHub Actions on a single Docker host — no Kubernetes required.

Every queued GitHub Actions job matching one of your configured capability tags gets a **clean, single-use runner container** registered with a one-time JIT configuration, mounted with only the credentials that profile allows, and removed automatically when the job finishes.

```yaml
jobs:
  build:
    runs-on: [self-hosted, dynamic-runner]
```

Nothing is hardcoded in source (no tenant IDs, client IDs, domains, secrets, or organization names). Fork the repository, create a **GitHub App**, set your repository secrets/variables, and run **Build** → **Deploy** against any fresh Ubuntu 22.04 or 24.04 x86_64 VM. Everything else — Docker Engine, PostgreSQL database & schema migrations, encryption keys, TLS certificates, controller, and runner images — is created automatically.

---

## Architecture

```mermaid
flowchart LR
    subgraph CICD["1. Build & Deploy (GitHub Actions)"]
        Fork["Fork / Push to main"] --> BuildWF["Build (build.yml)"]
        BuildWF -->|Publishes 2 images + manifest| GHCR["GHCR: controller & runner"]
        Op["Run Deploy (deploy.yml)"] -->|SSH + @sha256 digests| VM["Any Ubuntu 22.04/24.04 VM"]
        GHCR --> VM
    end

    subgraph Stack["2. Server Stack (Auto-provisioned via Docker Compose)"]
        Caddy["Caddy 2.8 (TLS 80/443 & Console UI)"] -->|/api & /healthz| Ctrl["Controller (Flask API + Poller + Reaper)"]
        Ctrl <-->|Auto-created DB & migrations| PG["PostgreSQL 17"]
        Ctrl -->|24h Auto-Sweep| PG
        Ctrl -->|Optional OIDC / Entra ID| Entra["SSO Provider"]
        Ctrl -->|Optional Graph API / SMTP| Mail["Email Alerts"]
    end

    subgraph Jobs["3. Ephemeral Job Execution"]
        Ctrl -->|Polls queued jobs (15s)| GH["GitHub Actions API"]
        Ctrl -->|Matches tags -> profile & creds| Docker["Docker Engine"]
        Docker -->|Spawns UID 10001 container| Runner["Runner Container (oci, aws, az, terraform, liquibase, psql, kubectl, helm, kubeconform, kubectl-validate, trivy, gh, docker)"]
        Runner -->|JIT config & job execution| GH
        Runner -->|Container logs archived| Ctrl
        Ctrl -->|Reaps exited container| Docker
    end
```

---

## Fresh Setup From Scratch (Any VM)

### Prerequisites on Your VM
- **OS**: Fresh **Ubuntu Server 22.04 LTS or 24.04 LTS** (`x86_64` / `amd64`)
- **Resources**: Minimum **4 GB RAM** and **15 GB free disk**
- **Network**: Ports **80** and **443** open to the internet (for Caddy automatic Let's Encrypt TLS) and SSH access (port 22 or custom) from GitHub Actions
- **DNS**: An `A` (or `AAAA`) record pointing your chosen domain (e.g. `runners.example.com`) to the VM's public IP

> You do **not** need to pre-install Docker, PostgreSQL, Caddy, or any CLI tools on the VM. `Deploy` installs Docker Engine + Docker Compose automatically if missing, starts PostgreSQL 17, creates the `runners` database, runs all schema migrations, generates `DATABASE_PASSWORD`, `ADMIN_API_TOKEN`, and `APP_MASTER_KEY`, and starts Caddy with automatic TLS.

### Step 1: Create a GitHub App (Only Manual External Resource)
1. In your GitHub Organization (or personal account), go to **Settings → Developer settings → GitHub Apps → New GitHub App**.
2. Fill in a name (e.g. `my-dynamic-runners`) and your console URL (`https://runners.example.com`). Uncheck **Webhook → Active** (the controller uses outbound polling; inbound webhooks are not required).
3. Grant **Repository permissions**:
   - **Actions**: Read-only
   - **Administration**: Read and write *(for generating JIT runner configs)*
   - **Metadata**: Read-only
4. Grant **Organization permissions**:
   - **Self-hosted runners**: Read and write
5. Create the app, note the **App ID**, generate and download the **Private key (`.pem`)**, then install the app on your organization (or selected repositories) and note the **Installation ID** from the install URL (`/installations/<id>`).

### Step 2: Fork & Configure Repository Secrets / Variables
Fork this repository, create a GitHub Environment named `production` (recommended with required reviewers), and set the following in **Settings → Secrets and variables → Actions**:

**Variables (`vars`):**
| Name | Example | Description |
|---|---|---|
| `DEPLOY_HOST` | `203.0.113.10` | VM IP address or hostname |
| `DEPLOY_USER` | `ubuntu` | SSH user with passwordless `sudo` |
| `DEPLOY_PORT` | `22` | Optional SSH port (defaults to `22`) |
| `DEPLOY_PATH` | `/opt/gh-dynamic-runners` | Install directory on the VM |
| `APP_DOMAIN` | `runners.example.com` | Lowercase DNS name pointing to the VM |
| `ACME_EMAIL` | `ops@example.com` | Email for Let's Encrypt TLS certificates |
| `GH_APP_ID` | `123456` | GitHub App ID from Step 1 |
| `GH_APP_INSTALLATION_ID` | `78901234` | GitHub App Installation ID from Step 1 |
| `RUNNER_GROUP` | `Default` | Optional GitHub runner group name |

**Secrets (`secrets`):**
| Name | Description |
|---|---|
| `DEPLOY_SSH_PRIVATE_KEY` | SSH private key for `DEPLOY_USER` |
| `DEPLOY_KNOWN_HOSTS` | Output of `ssh-keyscan -H <DEPLOY_HOST>` |
| `GH_APP_PRIVATE_KEY` | Contents of the GitHub App `.pem` private key |
| `INITIAL_ADMIN_PASSWORD` | Initial console `admin` password (minimum 12 characters, no single quotes or newlines) |

### Step 3: Run Build & Deploy
1. **Run `Build`** (`.github/workflows/build.yml` — runs automatically on push to `main`, or via **Actions → Build → Run workflow** with `publish=true`). Note the **Build Run ID** from the URL.
2. **Run `Deploy`** (**Actions → Deploy → Run workflow**):
   - `build_run_id`: the Build Run ID from above
   - `mode`: `ssh`
3. Once `Deploy` completes, open `https://<APP_DOMAIN>/` and sign in as `admin` with `INITIAL_ADMIN_PASSWORD`.

### Step 4: Configure in the Console UI
Inside the web console:
- **Configuration → Credentials**: Upload or paste kubeconfigs, OCI/AWS/Docker configs, or SSH keys (stored encrypted in PostgreSQL).
- **Configuration → Profiles and tags**: Map workflow capability tags (e.g. `dynamic-runner`) to runner groups, concurrency limits, and mounted credentials.
- **Configuration → Platform**:
  - **Email Notifications**: Configure **Microsoft Graph** (`Tenant ID`, `Client ID`, `Client Secret`, `From Email`, `From Name`) or **SMTP** (`Host`, `Port`, `Username`, `Password`).
  - **Single Sign-On (OIDC / Entra ID)**: Enter `Tenant ID`, `Client ID`, `Client Secret`, and enable SSO. Set your Entra App Redirect URI to `https://<APP_DOMAIN>/api/auth/sso/callback`.
  - **Database Retention (Auto-Sweep)**: Enabled by default at **24 hours** to automatically prune old executions, sessions, webhook deliveries, and audit logs.
- **Configuration → Users**: Manage local RBAC accounts (`Administrator`, `Auditor`, `Read only`).

---

## Images Built & Stack Components

Running **Build** produces **2 custom GHCR images** pinned by immutable `@sha256` digest in the build manifest:

| Image | Source | Purpose |
|---|---|---|
| `ghcr.io/<owner>/<repo>-controller:sha-<sha>` | [`backend/controller/Dockerfile`](backend/controller/Dockerfile) | Control Plane API, Web Console, GitHub Poller, Reaper, 24h DB Auto-Sweep, Container Log Archiver, Mailer & OIDC SSO |
| `ghcr.io/<owner>/<repo>-runner:sha-<sha>` | [`runner/image/base/Dockerfile`](runner/image/base/Dockerfile) | Single-use `ubuntu:24.04` runner (UID `10001`) with pre-installed CLIs: `oci`, `aws`, `az`, `terraform`, `liquibase`, `psql`, `kubectl`, `helm`, `helmfile`, `helm-docs`, `argocd`, `kubeconform`, `kubectl-validate`, `trivy`, `gh`, `docker`, `python3`, `jq`, `git` |

`docker-compose.yml` pairs those two built images with two standard upstream images:
- **`postgres:17-alpine`** — Automatically creates the `runners` database on first boot; the controller runs all forward-only schema migrations automatically on startup.
- **`caddy:2.8-alpine`** — Automatic HTTPS reverse proxy and static frontend server.

---

## Reference Documentation

| Document | Contents |
|---|---|
| [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) | Detailed installation, upgrades, rollback, backup, restore, key rotation, and troubleshooting |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Mermaid architecture diagram, request flow, and controller module layout |
| [docs/CONFIGURATION.md](docs/CONFIGURATION.md) | Capability tags, profiles, runner groups, and environment variables |
| [docs/RUNNER_PROFILES.md](docs/RUNNER_PROFILES.md) | Custom runner images and profile configuration |
| [docs/SECURITY.md](docs/SECURITY.md) | Trust boundaries, non-root execution, encryption at rest, and RBAC |
| [docs/LOGGING.md](docs/LOGGING.md) | Structured logs and per-execution container log capture |
| [docs/RELEASE_MANAGEMENT.md](docs/RELEASE_MANAGEMENT.md) | Optional GitOps release registry and environment promotion |

---

## Local Development & Verification

```bash
pip install -r backend/controller/requirements-dev.txt
ruff check backend/controller/app backend/controller/tests
node --check frontend/src/app.js
PYTHONPATH=backend/controller pytest -q backend/controller/tests
```

The PostgreSQL migration tests run when `TEST_DATABASE_URL` points at a PostgreSQL 17 instance (and are enforced in `Build` without skipping).
