# Architecture

```mermaid
flowchart LR
    subgraph BuildDeploy["CI/CD Build & Deploy"]
        Dev["Developer pushes to main"] --> BuildWF["GitHub Actions: Build (build.yml)"]
        BuildWF -->|Publishes 2 images + manifest| GHCR["GHCR: controller & runner images"]
        Op["Operator runs Deploy (deploy.yml)"] -->|Pulls immutable @sha256 digests| Host["Target Docker Host"]
        GHCR --> Host
    end

    subgraph ControlPlane["Server Stack (Docker Compose)"]
        Caddy["Caddy (TLS 80/443 & Console UI)"] -->|/api & /healthz| Ctrl["Controller (Flask API + Poller + Reaper)"]
        Ctrl <-->|Encrypted creds, SSO, Email, Executions, Audit| PG["PostgreSQL 17"]
        Ctrl -->|24h Auto-Sweep| PG
        Ctrl -->|Entra ID OIDC SSO| Entra["Microsoft Entra ID"]
        Ctrl -->|Graph sendMail / SMTP| Mail["Email Notifications"]
    end

    subgraph RunnerExec["Ephemeral Job Execution"]
        Ctrl -->|Polls queued jobs (15s)| GH["GitHub Actions API"]
        Ctrl -->|Matches tags -> profile & mounts creds| Docker["Docker Engine"]
        Docker -->|Spawns UID 10001 container| Runner["Runner Container (oci, aws, az, terraform, liquibase, psql, kubectl, helm, kubeconform, kubectl-validate, trivy, gh, docker)"]
        Runner -->|JIT config & job execution| GH
        Runner -->|Container logs archived| Ctrl
        Ctrl -->|Reaps exited container| Docker
    end
```

## Images Built & Required on a New Server

Running **Build** (`.github/workflows/build.yml`) builds and publishes **2 custom images** to GHCR (`ghcr.io/<owner>/<repo>-*`):

| Image | Source | Role on Server |
|---|---|---|
| `<owner>/<repo>-controller:sha-<sha>` | `backend/controller/Dockerfile` | Control Plane API, Web Console, GitHub Poller, Container Reaper, 24h DB Auto-Sweep, Container Log Archiver, Mailer & SSO |
| `<owner>/<repo>-runner:sha-<sha>` | `runner/image/base/Dockerfile` | Ephemeral GitHub Actions Runner (`ubuntu:24.04`, UID `10001`) with pre-installed CLIs (`oci`, `aws`, `az`, `terraform`, `liquibase`, `psql`, `kubectl`, `helm`, `helmfile`, `helm-docs`, `argocd`, `kubeconform`, `kubectl-validate`, `trivy`, `gh`, `docker`) |

In addition to those two custom images, `docker-compose.yml` uses two standard upstream images:
- **`postgres:17-alpine`** — Database (all configuration, encrypted credentials, SSO/email settings, executions, releases, and audit trail; no secrets or tenant IDs are hardcoded in source).
- **`caddy:2-alpine`** — TLS reverse proxy and static frontend host.

To run on a **brand new server** with zero manual tool dependencies:
1. Ensure Docker Engine + Docker Compose are installed on the host.
2. Run **Build** (produces the immutable build manifest with `@sha256` digests).
3. Run **Deploy** (`.github/workflows/deploy.yml`) targeting the new server.
4. Sign in to the console and configure GitHub App, Credentials, Runner Profiles, **Configuration → Platform** (Email / Entra ID SSO / 24h DB Retention), and **Configuration → Users**.

## Module Layout (`backend/controller/app/`)

Acyclic architecture:
`platform_config` → `metrics` → `github_client` → `routing` → `runners` → `api` → `main`.

| Module | Responsibility |
|---|---|
| `platform_config.py` | Environment `Settings`, `PlatformConfig` data classes, structured logging |
| `poller.py` | Outbound GitHub API poller checking for queued workflow jobs across active repositories |
| `routing.py` | Pure capability tag → active Admin UI profile resolution; target runner group assignment |
| `github_client.py` | App JWT → installation token; runner groups; single-use JIT token generation (`generate-jitconfig`) |
| `runners.py` | Docker container lifecycle; deterministic naming; credential planning & host mounts; reaper thread; storage cleanup |
| `database.py` | Connection pool; forward-only schema migrations; execution lifecycle; audit log; users & sessions; profiles catalog |
| `execution_log.py` | Per-execution classified, redacted structured log files and container log capture |
| `mailer.py` | Email notifications via Microsoft Graph (Client ID / Secret / Tenant ID) or SMTP |
| `redact.py` | Secret redaction (tokens, private keys, passwords) across logs and audit events |
| `release_management.py` | Normalized GitOps release visibility, dynamic matrix, attention items, Kargo & Argo CD provider abstraction |
| `api.py` | REST API for Operator Console (Auth, OIDC/Entra SSO, RBAC, Profiles, Storage, Email, Retention, Releases) |
| `main.py` | Application wiring, background thread management (`reaper`, `poller`, Prometheus metrics) |

## Routing Model

1. **Admin UI is Single Source of Truth**: Capability tags are defined in the database profile catalog with their assigned runner group, container image, and credential mounts.
2. **Fail-closed label matching**: The poller reads requested labels from queued jobs, ignores generic labels (`self-hosted`, `linux`, `windows`, `macos`, `x64`, `x86`, `arm`, `arm64`), and starts a runner only when every remaining label is a tag of exactly one active profile. Unknown tags, tags spanning two profiles, and two profiles that both match are all rejected.
3. **Deterministic Runner Naming**: `<actor>-<group>-<tag>-<timestamp>-<execution prefix>` (e.g. `octocat-default-build-20260831-150259-a1b2c3`), unique per execution and within GitHub's 64-character limit.
