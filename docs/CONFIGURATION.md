# Configuration & Dynamic Routing

The GitHub Dynamic Runner platform uses the **Admin UI / Database Catalog** as the **Single Source of Truth** for runner profiles and capability routing, with YAML serving as initial bootstrap defaults.

## Core Concepts

| Concept | Managed In | Description |
|---|---|---|
| **Capability Tags** | Admin UI (`/api/profiles`) | Labels requested by workflows (e.g. `oci`, `oci-dyn`, `winfotest`, `winfotest-dyn`, `winfo-runner`). |
| **Runner Group** | Admin UI (`/api/profiles`) | Target GitHub runner group (e.g. `winfo-rg`). The controller places the ephemeral runner directly into the group configured for the matching profile. |
| **Runner Profiles** | Admin UI (`/api/profiles`) | Container image (GHCR), CPU/Memory/PIDs limits, active/disabled state, and required/optional credentials. |
| **Credentials & Mounts** | Admin UI (`/api/credentials`) | Host source paths (`~/.oci`, `~/.kube`, `~/.aws`, `~/.docker`) mounted read-only (`ro`) into container. |

---

## Workflow Contract

Workflow authors only need to request the capability tag in `runs-on`:

```yaml
# OCI Workload
jobs:
  build:
    runs-on: [oci-dyn]
    steps:
      - uses: actions/checkout@v4
      - run: python3 -m pip install -r requirements.txt

# Automated Testing Workload
jobs:
  test:
    runs-on: [winfotest-dyn]
    steps:
      - uses: actions/checkout@v4
      - run: pytest

# General DevOps Workload
jobs:
  deploy:
    runs-on: [winfo-runner]
    steps:
      - uses: actions/checkout@v4
      - run: gh auth status
```

Generic labels (`self-hosted`, `linux`, `x64`) are completely ignored for routing decisions.

---

## Dynamic Profile Configuration (Admin UI)

Each runner profile defines:
- **Profile Name**: Identifier (e.g., `oci`, `winfotest`, `base`).
- **Capability Tags**: List of tags that trigger this profile (e.g., `["oci", "oci-dyn"]`).
- **Target Runner Group**: GitHub runner group (e.g., `winfo-rg`).
- **Runner Image**: Container image (e.g., `ghcr.io/winfosolutions/gh-runner-base:latest`).
- **Resource Limits**: CPU Limit (e.g. `1.0`), Memory Limit (e.g. `2g`), PIDs Limit (e.g. `512`).
- **Credential Mounts**: List of required and optional credentials.
- **Active State**: Toggle active / disabled. Disabled profiles reject queued jobs without provisioning.

---

## Environment Variables Reference

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `GITHUB_ORG` | Yes | - | GitHub Organization name (`WinfoSolutions`) |
| `GITHUB_ORG_URL` | Yes | - | Organization URL (`https://github.com/WinfoSolutions`) |
| `GITHUB_APP_ID` | Yes | - | GitHub App ID for authentication |
| `GITHUB_APP_INSTALLATION_ID` | Yes | - | GitHub App Installation ID |
| `GITHUB_APP_PRIVATE_KEY_PATH` | Yes | `/run/secrets/github-app.pem` | Path to RSA private key PEM file |
| `DATABASE_URL` | Yes | - | PostgreSQL connection string |
| `HOST_HOME` | No | `/home/runner` | Base directory for host credential mounts |
| `POLL_INTERVAL_SECONDS` | No | `15` | Polling interval for queued workflow jobs |
| `MAX_RUNNERS_TOTAL` | No | `10` | Concurrency ceiling for dynamic runners |
| `ADMIN_API_TOKEN` | No | - | Bearer token for CLI automation & scripting |
| `PROMETHEUS_PORT` | No | `9090` | Prometheus metrics scrape port |
| `KARGO_ENABLED` | No | `false` | Enable Kargo integration for GitOps release promotions |
| `KARGO_API_URL` | No | - | Kargo REST API endpoint URL |
| `KARGO_TOKEN` | No | - | Kargo API Bearer token (kept server-side only) |
| `ARGOCD_ENABLED` | No | `false` | Enable Argo CD integration for GitOps sync/health |
| `ARGOCD_API_URL` | No | - | Argo CD REST API endpoint URL |
| `ARGOCD_TOKEN` | No | - | Argo CD API Bearer token (kept server-side only) |

