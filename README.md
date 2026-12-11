# Dynamic Runners

A self-hosted control plane for GitHub Actions on a single Docker host, without Kubernetes.

It polls GitHub for queued jobs that ask for one of your configured capability tags, starts one single-use runner container per job, registers it with GitHub using a just-in-time configuration, and removes it when the job ends. An operator console shows runners, executions, configuration, users, cleanup and an audit trail.

```yaml
jobs:
  build:
    runs-on: [self-hosted, dynamic-runner]
```

## How it is deployed

Fork this repository, create your own GitHub App, set a handful of repository secrets and variables, run **Build**, then run **Deploy** against your own Ubuntu server. No code changes are needed.

The complete guide, from fork to upgrades, rollback, backup and key rotation, is **[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)**. It is the only installation guide for this repository.

- **Build** (`.github/workflows/build.yml`) validates, builds the controller and runner images, and on `main` publishes them to your fork's GHCR namespace with a build manifest. It never deploys.
- **Deploy** (`.github/workflows/deploy.yml`) runs only by hand, in the protected `production` environment, and installs the exact image digests of a chosen Build over SSH. Nothing is built on the server.

## What runs on the server

| Service | Image | Role |
|---|---|---|
| Caddy | `caddy:2-alpine` | TLS and the console; the only published ports (80, 443) |
| Controller | `<owner>/<repo>-controller` (built by `Build`) | Polls GitHub, starts/reaps runner containers, archives container logs, runs 24h DB auto-sweep, serves API + SSO + Graph/SMTP mail |
| PostgreSQL | `postgres:17-alpine` | Executions, users, sessions, profiles, encrypted credentials, SSO/email settings, audit trail |
| Runner containers | `<owner>/<repo>-runner` (built by `Build`) | Single-use `ubuntu:24.04` runners (UID `10001`) with `oci`, `aws`, `az`, `terraform`, `liquibase`, `psql`, `kubectl`, `helm`, `helmfile`, `helm-docs`, `argocd`, `kubeconform`, `kubectl-validate`, `trivy`, `gh`, and `docker` pre-installed |

All tenant IDs, client IDs, secrets, and credentials are configured through **Configuration → Platform** and **Configuration → Credentials** (and **Configuration → Users** for RBAC) — nothing is hardcoded in source, so the exact same `Build` + `Deploy` pipeline can stand up a brand new server cleanly. See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the Mermaid architecture diagram.

## Reference documents

| Document | Contents |
|---|---|
| [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) | Installation, GitHub App, secrets and variables, Build, Deploy, upgrade, rollback, backup, restore, troubleshooting |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Request flow and module layout |
| [docs/CONFIGURATION.md](docs/CONFIGURATION.md) | Capability tags, profiles, runner groups, environment variables |
| [docs/RUNNER_PROFILES.md](docs/RUNNER_PROFILES.md) | Adding a runner image and profile |
| [docs/SECURITY.md](docs/SECURITY.md) | Trust boundaries and controls |
| [docs/LOGGING.md](docs/LOGGING.md) | Process and execution logs |
| [docs/RELEASE_MANAGEMENT.md](docs/RELEASE_MANAGEMENT.md) | The optional release registry for other applications |
| [docs/adr/](docs/adr/) | Architecture decision records |
| [CHANGELOG.md](CHANGELOG.md) | Every change and the reason for it |

## Development

```bash
pip install -r backend/controller/requirements-dev.txt
ruff check backend/controller/app backend/controller/tests
PYTHONPATH=backend/controller pytest -q backend/controller/tests
```

The PostgreSQL migration tests run when `TEST_DATABASE_URL` points at a PostgreSQL 17 database and are skipped otherwise; Build runs them against a real database and fails if they are skipped.
