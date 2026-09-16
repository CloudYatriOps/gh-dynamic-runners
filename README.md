# GitHub Dynamic Runner Platform

A security-first, ephemeral containerized runner platform for GitHub Actions on Docker / Linux hosts without Kubernetes.

The platform continuously polls GitHub for queued workflow jobs, matches requested capability tags against active profiles configured in the Admin UI, provisions single-use Just-In-Time (JIT) ephemeral runners in the target GitHub runner group (`winfo-rg`), attaches necessary cloud credentials securely as read-only host mounts, executes workloads in isolated containers, and automatically reaps all resources upon job completion.

---

## Table of Contents

1. [Architecture & Request Flow](#1-architecture--request-flow)
2. [Directory Structure & `infra/` Purpose](#2-directory-structure--infra-purpose)
3. [Controller Backend Architecture](#3-controller-backend-architecture)
4. [Frontend Operator Console & Admin UI](#4-frontend-operator-console--admin-ui)
5. [Database Schema & State Persistence](#5-database-schema--state-persistence)
6. [Capability Tags, Profiles & Runner Groups](#6-capability-tags-profiles--runner-groups)
7. [Runner Provisioning & Ephemeral Lifecycle](#7-runner-provisioning--ephemeral-lifecycle)
8. [Credentials & Remote Host Mounts](#8-credentials--remote-host-mounts)
9. [Headless GitHub CLI Authentication](#9-headless-github-cli-authentication)
10. [Host Storage Monitoring & Automated Cleanup](#10-host-storage-monitoring--automated-cleanup)
11. [Liveness & Deep Health Checks](#11-liveness--deep-health-checks)
12. [Temporary Pause & Resume Provisioning](#12-temporary-pause--resume-provisioning)
13. [Security, RBAC & Isolation](#13-security-rbac--isolation)
14. [Configuration & Environment Variables](#14-configuration--environment-variables)
15. [Deployment & Operations](#15-deployment--operations)
16. [Testing, CI/CD & E2E Validation](#16-testing-cicd--e2e-validation)
17. [Troubleshooting & Common Failure Scenarios](#17-troubleshooting--common-failure-scenarios)
18. [GitOps Release Management Dashboard](#18-gitops-release-management-dashboard)

---

## 1. Architecture & Request Flow

```
[ GitHub Actions Workflow ]
         │ (Queued Job with capability labels e.g. [oci-dyn] or [winfotest-dyn])
         ▼
[ GitHub REST API: /repos/{owner}/{repo}/actions/runs/{run_id}/jobs ]
         ▲
         │ (Outbound HTTPS polling every 15s using GitHub App JWT / Installation Token)
         ▼
[ Controller Poller Thread (app/poller.py) ]
         │
         ├─► [ Check Pause State (database.is_provisioning_paused) ]
         │        └─ (If paused, hold without provisioning)
         │
         ├─► [ Resolve Capability Tag (app/routing.py) ]
         │        ├─ Ignore generic labels ('self-hosted', 'linux', etc.)
         │        ├─ Match job labels against active Admin UI runner profiles
         │        └─ Select profile (Image, Resources, Runner Group: winfo-rg)
         │
         ├─► [ Generate Deterministic Name (app/runners.py) ]
         │        └─ Format: <actor>-<group>-<tag>-<timestamp> (max 64 chars)
         │
         ├─► [ Generate JIT Config (app/github_client.py) ]
         │        └─ POST /orgs/{org}/actions/runner-groups/{id}/runners/generate-jitconfig
         │
         ├─► [ Plan & Mount Credentials (app/runners.py) ]
         │        └─ Read-only mounts for ~/.oci, ~/.kube, ~/.aws, ~/.docker
         │
         ├─► [ Start Ephemeral Docker Container ]
         │        ├─ GH_TOKEN injected for headless `gh` CLI auth
         │        ├─ Docker socket strictly omitted (no host root escape)
         │        └─ Labels: gh-dynamic-runner.managed=true
         │
         ▼
[ Ephemeral Runner Executes Workflow Step(s) ]
         │
         ▼
[ Controller Reaper Thread (app/runners.py) ]
         └─ Reaps container, cleans database state, frees host storage
```

---

## 2. Directory Structure & `infra/` Purpose

```
gh-dynamic-runners/
├── .github/
│   └── workflows/
│       ├── validate.yml             # Pull request & push unit test / lint CI pipeline
│       ├── build-runner-images.yml  # Automated GHCR runner image builder
│       ├── deploy.yml               # CD workflow deploying controller to winfodevops01
│       └── e2e-dynamic-runner.yml   # Primary E2E validation matrix
├── backend/
│   └── controller/
│       ├── app/                     # Controller Flask application & poller modules
│       │   ├── api.py               # REST API endpoints (Auth, Profiles, Storage, Health)
│       │   ├── database.py          # PostgreSQL migrations & persistence layer
│       │   ├── github_client.py     # GitHub App authentication & JIT token minting
│       │   ├── poller.py            # Outbound queued-workflow polling engine
│       │   ├── routing.py           # Single-source-of-truth capability tag routing
│       │   ├── runners.py           # Docker container provisioning, naming, & reaping
│       │   └── main.py              # Application entrypoint & background thread manager
│       ├── tests/                   # Pytest test suite (59+ unit & integration tests)
│       └── Dockerfile               # Controller container definition
├── frontend/
│   ├── index.html                   # Operator Console Single Page Application
│   └── src/
│       ├── app.js                   # Alpine.js reactive state manager & Admin UI logic
│       └── style.css                # Enterprise design styling
├── infra/
│   ├── docker/
│   │   ├── docker-compose.yml       # Production container orchestration
│   │   └── .env.example             # Template for production environment variables
│   ├── nginx/
│   │   └── runner-controller.conf   # Reverse proxy configuration with TLS termination
│   └── scripts/
│       ├── discover-runtime-host.sh # Host discovery & diagnostic script
│       └── render-env.sh            # Safe environment renderer for deployment
├── runner/
│   └── image/
│       └── base/                    # Ephemeral runner container Dockerfile & entrypoint
└── docs/                            # Comprehensive architectural & operational guides
```

### `infra/` Folder Purpose:
- **`infra/docker/docker-compose.yml`**: Production compose definition managing `postgres` (PostgreSQL 16 with health check), `controller` (Gunicorn/Flask runner daemon with `/var/run/docker.sock` mount for container lifecycle management), and `frontend` (Nginx serving the web UI).
- **`infra/nginx/runner-controller.conf`**: Configures Nginx reverse proxy with TLS termination on `gha.winfosolutions.com`, routing `/api/` and `/healthz` to backend controller (`127.0.0.1:8889`), `/metrics` to Prometheus (`127.0.0.1:9090`), and static frontend assets with security headers.
- **`infra/scripts/render-env.sh`**: Safely renders the production `.env` file during deployment from host/runner secrets without exposing credentials in command logs.

---

## 3. Controller Backend Architecture

The controller backend is built with Python 3.12, Flask, Gunicorn, PostgreSQL (`psycopg`), and Docker SDK:

- **`poller.py`**: Runs as a background daemon thread. Discovers active repositories under the GitHub App installation and polls for queued workflow jobs every 15 seconds. If a queued job's capability tags match an active profile in the database, it provisions an ephemeral runner immediately.
- **`routing.py`**: Enforces strict capability-tag resolution. Generic labels (`self-hosted`, `linux`, `x64`, `winfo-runner`) are ignored; only active capability tags configured in the Admin UI/database trigger runner creation.
- **`runners.py`**: Manages Docker containers labeled with `gh-dynamic-runner.managed=true`, enforces CPU/Memory limits, injects headless GitHub tokens, creates deterministic names, and reaps exited containers.
- **`github_client.py`**: Authenticates as a GitHub App using RS256 JWTs, mints short-lived installation access tokens, and requests single-use JIT runner configurations.

---

## 4. Frontend Operator Console & Admin UI

The Operator Console is an interactive Single Page Application (SPA) providing:
1. **Live Dashboard**: Real-time status cards (Queued, Running, Completed, Failed executions, Docker engine status, Host Storage capacity bar).
2. **Provisioning State Controls**: Top-level Admin Pause/Resume banner to pause or resume runner provisioning instantaneously.
3. **Runner Profiles Management**: Full CRUD interface for capability tags, runner groups (`winfo-rg`), Docker images, resource limits (CPU/Memory/PIDs), required/optional credential mounts, and active/disabled toggle.
4. **Credential Management**: Manage remote server credential paths (`~/.oci`, `~/.kube`, `~/.aws`, `~/.docker`) and upload credential files safely.
5. **Storage Capacity & Pruning**: Host disk usage telemetry with one-click cleanup for dangling images and exited containers.
6. **RBAC & User Management**: Admin user management, temporary passwords, forced password resets, and session tracking.

---

## 5. Database Schema & State Persistence

PostgreSQL schema migrations are version-controlled and applied idempotently on startup:

- **`schema_migrations`**: Tracks applied schema versions (Migrations 1–11).
- **`executions`**: Records full workflow execution lifecycle (`github_job_id`, `runner_name`, `runner_group`, `profile`, `image`, `labels`, `state`, `actor`, `queued_at`, `started_at`, `completed_at`, `duration_seconds`).
- **`runner_profiles`**: Admin UI profile catalog (`name`, `runner_group`, `runner_tags`, `image`, `cpu_limit`, `memory_limit`, `pids_limit`, `required_credentials`, `optional_credentials`, `is_active`).
- **`credential_configs`**: Remote host credential mounts and configurations (`name`, `source`, `target`, `mode`, `file_name`, `is_active`).
- **`platform_settings`**: Global platform state including `provisioning_paused` boolean and audit metadata.
- **`ui_users` & `ui_sessions`**: User accounts, hashed passwords (PBKDF2-SHA256), roles (`read`, `audit`, `admin`), and 1-hour session tokens.
- **`audit_events`**: Audit log recording every admin action, login, credential update, profile toggle, and pause/resume event.

---

## 6. Capability Tags, Profiles & Runner Groups

The Admin UI is the **Single Source of Truth** for runner profiles:

| Profile Name | Capability Tags | Runner Group | Image | Credentials | Active |
|---|---|---|---|---|---|
| `oci` | `["oci", "oci-dyn"]` | `winfo-rg` | `ghcr.io/winfosolutions/gh-runner-base:latest` | `oci`, `kube`, `git` | Yes |
| `winfotest` | `["winfotest", "winfotest-dyn"]` | `winfo-rg` | `ghcr.io/winfosolutions/gh-runner-base:latest` | `oci`, `kube`, `git` | Yes |
| `base` | `["winfo-runner"]` | `winfo-rg` | `ghcr.io/winfosolutions/gh-runner-base:latest` | `git`, `docker` | Yes |

### Workflow Request Contract
Workflow authors only need to request the capability tag in `runs-on`:
```yaml
# Example 1: OCI workload
jobs:
  build:
    runs-on: [oci-dyn]
    steps:
      - uses: actions/checkout@v4
      - run: python3 -m pip install -r requirements.txt

# Example 2: General DevOps workload
jobs:
  deploy:
    runs-on: [winfo-runner]
    steps:
      - uses: actions/checkout@v4
      - run: gh auth status
```

---

## 7. Runner Provisioning & Ephemeral Lifecycle

1. **Detection**: Poller discovers a queued workflow job requesting labels e.g. `[oci-dyn]`.
2. **Resolution**: `resolve()` matches `oci-dyn` against profile `oci`, resolving target group `winfo-rg` and image `gh-runner-base:latest`.
3. **Naming**: `generate_runner_name()` constructs `<actor>-<group>-<tag>-<timestamp>` (e.g. `productit-winfo-winfo-rg-oci-dyn-20260831-150259`), preserving the actor while respecting GitHub's 64-char boundary.
4. **JIT Minting**: GitHub App requests a single-use JIT configuration blob from GitHub API.
5. **Docker Execution**: Ephemeral container starts with JIT config, executes exactly one job, and exits.
6. **Reaping**: Background reaper inspects exited containers, logs duration, records completion state in DB, and removes container.

---

## 8. Credentials & Remote Host Mounts

Remote server credentials located on the host (`/home/runner/.oci`, `/home/runner/.kube`, etc.) are mounted securely:
- Configured via Admin UI (`/api/credentials`).
- Mounted strictly as **Read-Only (`ro`)** into `/home/runner/.oci`, `/home/runner/.kube`, `/home/runner/.aws`.
- Verified inside the runner workload to ensure workflows cannot tamper with or overwrite host credentials.
- Missing optional credentials never crash startup; missing required credentials fail the specific job cleanly.

---

## 9. Headless GitHub CLI Authentication

- The controller automatically mints a short-lived GitHub API token and injects it as `GH_TOKEN` and `GITHUB_TOKEN` into the runner container environment.
- Ephemeral containers can immediately run `gh` CLI commands non-interactively without requiring `gh auth login`, browser authorization, or device codes.

---

## 10. Host Storage Monitoring & Automated Cleanup

- **Telemetry**: `/api/platform/storage` reports total, used, free host disk space, and percent utilization.
- **Thresholds**:
  - `healthy`: < 80% used
  - `warning`: 80% - 90% used
  - `critical`: > 90% used
- **Automated & Manual Cleanup**: `/api/platform/storage/cleanup` prunes exited dynamic runner containers and untagged/dangling Docker images, preventing disk exhaustion.

---

## 11. Liveness & Deep Health Checks

The endpoint `/healthz` performs deep validation of all controller dependencies:
- **Docker**: Executes `docker.ping()` on `/var/run/docker.sock`.
- **Database**: Runs `SELECT 1` on PostgreSQL connection pool and checks migration level.
- **GitHub App**: Verifies App ID, private key format, and installation token minting.
- **Storage**: Checks disk usage metrics.

Returns HTTP `200 OK` when all services are healthy, or `503 Service Unavailable` if any dependency is degraded.

---

## 12. Temporary Pause & Resume Provisioning

Administrators can pause runner provisioning at any time from the UI or API:
- **Pause (`POST /api/platform/provisioning/pause`)**: Holds all new queued workflow jobs without creating containers. Existing running jobs finish normally.
- **Resume (`POST /api/platform/provisioning/resume`)**: Immediately resumes polling and provisioning queued jobs.
- **Persistence**: Persisted in PostgreSQL (`platform_settings`), surviving controller restarts.

---

## 13. Security, RBAC & Isolation

- **In-Container Sudo & Package Management**: Workflow steps can run `sudo` for package installations and network config.
- **Docker Engine & Buildx Support**: `/var/run/docker.sock` is mounted when available on host, enabling `docker buildx` and `docker/build-push-action` steps without requiring nested DinD or custom workflow adjustments.
- **RBAC**:
  - `admin`: Full access (provisioning toggle, profile CRUD, credential management, user CRUD).
  - `audit`: Read access + Audit logs.
  - `read`: Operator view only.
- **Secret Redaction**: All API logs, audit events, and error outputs redact passwords, tokens, and private keys (`[REDACTED]`).

---

## 14. Configuration & Environment Variables

| Variable | Description | Default |
|---|---|---|
| `GITHUB_ORG` | Target GitHub Organization | `WinfoSolutions` |
| `GITHUB_ORG_URL` | Organization URL | `https://github.com/WinfoSolutions` |
| `GITHUB_APP_ID` | GitHub App ID | (Secret) |
| `GITHUB_APP_INSTALLATION_ID` | GitHub App Installation ID | (Secret) |
| `GITHUB_APP_PRIVATE_KEY_PATH` | Path to PEM private key | `/run/secrets/github-app.pem` |
| `DATABASE_URL` | PostgreSQL connection string | `postgresql://...@postgres:5432/runner_controller` |
| `HOST_HOME` | Base home directory for mounts | `/home/runner` |
| `POLL_INTERVAL_SECONDS` | Queued job polling interval | `15` |
| `MAX_RUNNERS_TOTAL` | Global concurrency ceiling | `10` |
| `ADMIN_API_TOKEN` | Bearer token for CLI automation | (Secret) |

---

## 15. Deployment & Operations

Deployment is fully automated via GitHub Actions:
```bash
# Deploy latest changes to winfodevops01
gh workflow run deploy.yml --ref main
```

The deploy workflow:
1. Validates required GitHub secrets.
2. Synchronizes repository files to `/u02/ghrunner/actions-runner/gh-dynamic-runners`.
3. Renders runtime configuration and secrets into `infra/docker/.env`.
4. Starts PostgreSQL and waits for healthy status.
5. Builds and launches `controller` and `frontend` containers via `docker compose`.
6. Executes `/healthz` verification.

---

## 16. Testing, CI/CD & E2E Validation

### Local Unit Tests
```bash
pytest -v backend/controller/tests
```

### Live E2E Matrix Execution
```bash
gh workflow run e2e-dynamic-runner.yml --ref main
```
The E2E workflow verifies:
- Ephemeral runner creation for `oci-dyn`, `winfotest-dyn`, and `winfo-runner`.
- Correct runner group assignment (`winfo-rg`).
- Docker socket isolation.
- Read-only credential mount verification.
- Headless `gh` CLI authentication.
- Automatic container reaping upon completion.

---

## 17. Troubleshooting & Common Failure Scenarios

### 1. Queued Job Not Picked Up
- Check if capability tag is configured in Admin UI (`/api/profiles`).
- Verify the profile is **Active**.
- Check if provisioning is paused (`/api/platform/provisioning`).
- Verify controller poller is running: `docker logs gh-dynamic-runners-controller`.

### 2. GitHub CLI `gh: command not found` or Auth Failure
- Verify the runner image has `gh` installed (`gh-runner-base:latest`).
- Check controller logs for GitHub App installation token errors.

### 3. Missing Credential Error
- Verify the host has the requested credential path (`/home/runner/.oci/config`).
- In Admin UI (`/api/credentials`), ensure the credential config is active.

### 4. Storage Exhaustion / Warning
- In the Dashboard, click **Clean Stale Resources** or trigger `POST /api/platform/storage/cleanup`.

---

## 18. GitOps Release Management Dashboard

### Purpose & Separation of Concerns
The Release Management dashboard provides unified release visibility across environments (e.g. DEV, QA, STAGE, PROD) answering the critical operator questions from ONE screen:
- **What is available?** Latest release version, Git revision, container image, and Helm chart.
- **What is deployed & where?** Current version per environment and sync/health status.
- **What is leading or behind?** Authoritative position difference (e.g. `CURRENT`, `1 BEHIND`, `3 BEHIND`).
- **What is blocked & why?** Detailed blockers (e.g. approval required, verification failed).
- **How long has it been there?** Stage deployment age.

> **Important Architectural Separation:**
> - **Dynamic Runner:** Ephemeral GitHub Actions runner provisioning.
> - **Kargo:** Promotion orchestration / Freight pipeline.
> - **Argo CD:** GitOps reconciliation & Kubernetes deployment.
> - **Release Management:** Read-only operational visibility & cheat sheet.

### Unconfigured / Standby Mode (Zero Fake Data)
When Kargo or Argo CD is not configured, the dashboard operates cleanly in **Standby Mode** with zero synthetic data. The core Dynamic Runner system remains 100% operational without external GitOps dependencies.

To enable live release visibility:
```bash
KARGO_ENABLED=true
KARGO_API_URL=https://kargo.internal.domain
KARGO_TOKEN=secret-token

ARGOCD_ENABLED=true
ARGOCD_API_URL=https://argocd.internal.domain
ARGOCD_TOKEN=secret-token
```

