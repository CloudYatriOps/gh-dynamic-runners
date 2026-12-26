# Dynamic Runners

A self-hosted control plane for **GitHub Actions** on a single Docker host — **no Kubernetes required**.

Every queued GitHub Actions job matching one of your configured capability tags gets a **clean, single-use runner container** registered with a one-time JIT configuration, mounted with only the credentials that profile allows, and removed automatically when the job finishes.

```yaml
jobs:
  build:
    runs-on: [self-hosted, dynamic-runner]
```

**100% Organization-Agnostic:** Nothing is hardcoded in source — no organization names, domains, tenant IDs, client IDs, hostnames, or secrets. Clone or fork the repository, create a **GitHub App**, configure your repository secrets/variables, and merge to `main`. Docker Engine, PostgreSQL 17, schema migrations, encryption keys, Let's Encrypt TLS certificates, the controller, and the runner image are all provisioned automatically.

---

## Architecture

```mermaid
flowchart LR
    subgraph CICD["1. Pull Request -> Build -> Auto-Deploy"]
        PR["Pull Request to main"] --> BuildPR["Build (build.yml): Lint, Tests, Compose & Image Checks"]
        BuildPR -->|Merge to main| BuildMain["Build (build.yml): Publishes 2 GHCR images + manifest"]
        BuildMain -->|workflow_run on success| DeployWF["Deploy (deploy.yml): Verifies manifest & deploys @sha256 digests"]
        DeployWF --> VM["Any x86_64 Linux Host"]
    end

    subgraph Stack["2. Server Stack (Auto-provisioned via Docker Compose)"]
        Caddy["Caddy 2.8 (TLS 80/443 & Console UI)"] -->|/api & /healthz| Ctrl["Controller (Flask API + Poller + Reaper)"]
        Ctrl <-->|Auto-created DB & migrations| PG["PostgreSQL 17"]
        Ctrl -->|Optional OIDC SSO| SSO["OIDC / Entra ID"]
        Ctrl -->|Optional Graph API / SMTP| Mail["Email Alerts"]
    end

    subgraph Jobs["3. Ephemeral Job Execution"]
        Ctrl -->|Polls queued jobs (5s)| GH["GitHub Actions API"]
        Ctrl -->|Matches tags -> profile & creds| Docker["Docker Engine"]
        Docker -->|Spawns UID 10001 container| Runner["Runner Container"]
        Runner -->|JIT config & job execution| GH
        Runner -->|Container logs archived| Ctrl
        Ctrl -->|Reaps exited container| Docker
    end
```

---

## Prerequisites

Make sure you have the following before starting:

1. **A GitHub Organization** (required — GitHub's organization runner-group and JIT runner APIs do not exist on personal accounts). You need **Organization Owner/Admin** rights to create and install the GitHub App and manage runner groups.
2. **A Linux Server (VM)**:
   - **OS**: Any **`x86_64` Linux** with Docker Engine + Compose v2 (if Docker is missing, `Deploy` auto-installs it on Ubuntu 22.04/24.04, Debian, Oracle Linux / OEL, RHEL, CentOS, Rocky, AlmaLinux, and Fedora)
   - **Resources**: Minimum **2 vCPUs, 4 GB RAM, 40 GB disk** (at least 15 GB free)
   - **Access**: An SSH user with passwordless `sudo` (`NOPASSWD`)
   - **Ports**: Inbound **80** and **443** open (for Caddy Let's Encrypt TLS) and **22** (or custom SSH port) for deployments
   - **DNS**: An `A` (or `AAAA`) record pointing your domain (e.g. `runners.example.com`) to the VM's public IP
3. **Local tools** (optional, only for automated setup via script):
   - **Python 3** (stdlib only — no `pip install` needed)
   - **GitHub CLI (`gh`)** authenticated with admin access to your repository (`gh auth login`)

> You do **not** need to pre-install Docker, PostgreSQL, Caddy, or any CLI tools on the VM. `Deploy` installs Docker Engine + Docker Compose automatically if missing, starts PostgreSQL 17, runs all schema migrations, generates `DATABASE_PASSWORD`, `ADMIN_API_TOKEN`, and `APP_MASTER_KEY`, and configures Caddy with automatic TLS.

---

## Easy 4-Step Setup

### Step 1: Fork (or Clone) the Repository
1. Fork this repository into your **GitHub Organization** (or clone and push to a new repo in your org).
2. Keep it private unless you want your GHCR container images to be public (GHCR inherits repo visibility).
3. Image names are automatically derived from your repo:
   - `ghcr.io/<owner>/<repo>-controller`
   - `ghcr.io/<owner>/<repo>-runner`

### Step 2: Create & Install the GitHub App

#### Option A — Automated Manifest Script (Recommended)
Run the included zero-dependency helper script to pre-fill all permissions, generate the private key (`.pem`), and upload `GH_APP_ID` and `GH_APP_PRIVATE_KEY` using `gh`:

```bash
python3 infra/scripts/create-github-app.py \
  --org <your-org> \
  --app-url https://<your-domain> \
  --repo <your-org>/<your-repo> \
  --set-gh-secrets
```

Add `--with-releases` if you plan to use the Release Management dashboard, or `--with-activity` for the Activity tab.

Then open the printed **Install URL**, install the App on your organization (all or selected repositories), and record the numeric **Installation ID** from `/installations/<id>`:

```bash
gh variable set GH_APP_INSTALLATION_ID -R <your-org>/<your-repo> --body <installation-id>
```

#### Option B — Manual GitHub UI
1. Go to **Organization Settings → Developer settings → GitHub Apps → New GitHub App**.
2. Set **Name** (e.g. `dynamic-runners-<org>`) and **Homepage URL** (`https://<your-domain>`).
3. Uncheck **Webhook → Active** (the controller uses outbound polling only — no inbound webhooks needed).
4. Set **Permissions**:

| Scope | Permission | Access | Required? |
|---|---|---|---|
| Organization | **Self-hosted runners** | Read and write | **Yes** |
| Repository | **Actions** | Read-only | **Yes** *(Read & write only if using Releases to dispatch workflows)* |
| Repository | **Metadata** | Read-only | **Yes** *(selected automatically)* |
| Repository | **Contents** | Read-only | Optional *(Releases / Activity tabs)* |
| Repository | **Pull requests** | Read-only | Optional *(Activity tab)* |

   > Do **not** grant Repository **Administration** — it is not required for organization self-hosted runners.

5. Click **Create GitHub App**, note the **App ID**, generate and download the **Private key (`.pem`)**.
6. Click **Install App**, install it on your organization, and note the **Installation ID** from `/installations/<id>`.

### Step 3: Configure Repository Secrets, Variables & Branch Protection

Set these in **Settings → Secrets and variables → Actions** (or via `gh secret set` / `gh variable set`):

**Variables (`vars`):**
| Name | Required | Example | Description |
|---|---|---|---|
| `DEPLOY_HOST` | Yes | `203.0.113.10` | Target VM hostname or IPv4 address |
| `DEPLOY_USER` | Yes | `deploy` | SSH user with passwordless `sudo` |
| `DEPLOY_PORT` | No | `22` | SSH port (defaults to `22`) |
| `DEPLOY_PATH` | Yes | `/opt/gh-dynamic-runners` | Install directory on the VM |
| `APP_DOMAIN` | Yes | `runners.example.com` | Lowercase DNS name pointing to the VM |
| `ACME_EMAIL` | Yes | `ops@example.com` | Email for Let's Encrypt TLS & initial admin |
| `GH_APP_ID` | Yes | `123456` | GitHub App ID from Step 2 |
| `GH_APP_INSTALLATION_ID` | Yes | `78901234` | GitHub App Installation ID from Step 2 |
| `RUNNER_GROUP` | No | `Default` | Existing GitHub runner group name |
| `DEPLOY_MODE` | No | `ssh` | `ssh` (default) or `host-runner` |
| `AUTO_DEPLOY` | No | `true` | Set `false` to disable auto-deploy on merge to `main` |

**Secrets (`secrets`):**
| Name | Required | Description |
|---|---|---|
| `DEPLOY_SSH_PRIVATE_KEY` | Yes | Full SSH private key for `DEPLOY_USER` |
| `DEPLOY_KNOWN_HOSTS` | Yes | Output of `ssh-keyscan -p <port> <DEPLOY_HOST>` |
| `GH_APP_PRIVATE_KEY` | Yes | Full contents of the GitHub App `.pem` private key |
| `INITIAL_ADMIN_PASSWORD` | Yes | Initial console `admin` password (min 12 chars, no single quotes or newlines) |

**Recommended repository protections:**
1. Create a GitHub Environment named **`production`** (**Settings → Environments → New environment**). Restrict deployment branches to `main`, and optionally add **Required reviewers** for manual approval before deployment.
2. Protect the **`main`** branch (**Settings → Branches**):
   - Require a pull request before merging
   - Require status checks to pass (`Validate` and `Build images`) and branch to be up to date
   - Enforce rules for administrators, block force pushes, and block branch deletion

### Step 4: Merge to `main` (Automatic Build & Deploy)
- Every **pull request** runs `Build` (lint, workflow lint, unit/security/PostgreSQL migration tests, bundle/Compose validation, and Docker image verification).
- When a PR is **merged to `main`**, `Build` publishes immutable `@sha256` digests to GHCR, and `Deploy` automatically deploys those exact verified digests to your server via `workflow_run` (waiting for approval if `production` has required reviewers).
- For manual deployments or rollbacks, run **Actions → Deploy → Run workflow** with any successful `build_run_id`.
- Open `https://<APP_DOMAIN>/`, sign in as `admin` with `INITIAL_ADMIN_PASSWORD`, and set a new password when prompted.

Inside the web console:
- **Configuration → Credentials**: Upload or paste kubeconfigs, cloud configs, or SSH keys (encrypted at rest with AES-256-GCM).
- **Configuration → Profiles and tags**: Map workflow tags (e.g. `dynamic-runner`) to runner groups, resource limits, and credentials.
- **Configuration → Platform**: Configure **Microsoft Graph** or **SMTP** email notifications, **OIDC / Entra ID SSO** (redirect URI: `https://<APP_DOMAIN>/api/auth/sso/callback`), and **Database Retention** (24h auto-sweep).
- **Configuration → Users**: Manage local RBAC accounts (`Administrator`, `Auditor`, `Read only`).

---

## Images & Stack Components

`Build` publishes **2 custom GHCR images** pinned by immutable `@sha256` digest:

| Image | Source | Purpose |
|---|---|---|
| `ghcr.io/<owner>/<repo>-controller:sha-<sha>` | [`backend/controller/Dockerfile`](backend/controller/Dockerfile) | Control Plane API, Web Console, GitHub Poller, Reaper, DB Auto-Sweep, Log Archiver, Mailer & OIDC SSO |
| `ghcr.io/<owner>/<repo>-runner:sha-<sha>` | [`runner/image/base/Dockerfile`](runner/image/base/Dockerfile) | Single-use `ubuntu:24.04` runner (UID `10001`) with `oci`, `aws`, `az`, `terraform`, `liquibase`, `psql`, `kubectl`, `helm`, `helmfile`, `helm-docs`, `argocd`, `kubeconform`, `kubectl-validate`, `trivy`, `gh`, `docker`, `python3`, `jq`, `git` |

Paired in `docker-compose.yml` with upstream images:
- **`postgres:17-alpine`** — Automatically initialized; additive migrations run on controller startup.
- **`caddy:2.8-alpine`** — Automatic HTTPS reverse proxy and static console server.

---

## Reference Documentation

| Document | Contents |
|---|---|
| [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) | Full installation, upgrades, rollback, backup, restore, key rotation, host-adoption mode, and troubleshooting |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Architecture diagram, request flow, and controller module layout |
| [docs/CONFIGURATION.md](docs/CONFIGURATION.md) | Capability tags, profiles, runner groups, and environment variables |
| [docs/RUNNER_PROFILES.md](docs/RUNNER_PROFILES.md) | Custom runner images and profile configuration |
| [docs/SECURITY.md](docs/SECURITY.md) | Trust boundaries, non-root execution, encryption at rest, and RBAC |
| [docs/LOGGING.md](docs/LOGGING.md) | Structured logs and per-execution container log capture |
| [docs/RELEASE_MANAGEMENT.md](docs/RELEASE_MANAGEMENT.md) | Optional GitOps release registry and environment promotion |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Pull request and contribution guidelines |

---

## Local Development & Verification

```bash
pip install -r backend/controller/requirements-dev.txt
ruff check backend/controller/app backend/controller/tests
node --check frontend/src/app.js
PYTHONPATH=backend/controller pytest -q backend/controller/tests
```

PostgreSQL migration tests run when `TEST_DATABASE_URL` points at a PostgreSQL 17 instance (and are enforced in CI without skipping).
