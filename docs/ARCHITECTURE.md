# Architecture

```text
Developer
    │
    │ git push
    ▼
GitHub Actions (deploy.yml)
    │
    │ runs on winfodevops01 host runner
    ▼
winfodevops01: Docker Engine, PostgreSQL, controller, frontend
    │
    │ Outbound REST Polling (every 15s, App JWT / Installation Token)
    ▼
Dynamic Runner Controller (app/poller.py)
    │
    ├──► Check Provisioning Pause State (database.is_provisioning_paused)
    ├──► Resolve Capability Tags -> Active Admin UI Profiles (app/routing.py)
    ├──► Target Runner Group: winfo-rg (app/routing.py)
    ├──► Deterministic Naming: <actor>-<group>-<tag>-<ts> (app/runners.py)
    ├──► GitHub App: installation token, runner-group lookup, JIT config (app/github_client.py)
    ├──► PostgreSQL: execution records, audit logs, profiles, credentials (app/database.py)
    └──► Docker: ephemeral runner container with read-only credential mounts (app/runners.py)
            │ (no Docker socket exposed, non-privileged UID 1000, cap_drop: ALL)
            ▼
Ephemeral runner registers via single-use JIT config, executes workflow job,
exits immediately upon job completion, container is reaped by reaper thread.

Frontend (Nginx SPA) ──proxies /api/ and /healthz──► Controller Flask Backend
```

## Module Layout (`backend/controller/app/`)

Acyclic architecture:
`platform_config` → `metrics` → `github_client` → `routing` → `runners` → `api` → `main`.

| Module | Responsibility |
|---|---|
| `platform_config.py` | Environment `Settings`, `PlatformConfig` data classes, structured logging |
| `poller.py` | Outbound GitHub API poller checking for queued workflow jobs across active repositories |
| `routing.py` | Pure capability tag → active Admin UI profile resolution; target runner group (`winfo-rg`) assignment |
| `github_client.py` | App JWT → installation token; runner groups; single-use JIT token generation (`generate-jitconfig`) |
| `runners.py` | Docker container lifecycle; deterministic naming; credential planning & host mounts; reaper thread; storage cleanup |
| `database.py` | Connection pool; forward-only schema migrations; execution lifecycle; audit log; users & sessions; profiles catalog |
| `execution_log.py` | Per-execution classified, redacted structured log files |
| `redact.py` | Secret redaction (tokens, private keys, passwords) across logs and audit events |
| `release_management.py` | Normalized GitOps release visibility, dynamic matrix, attention items, Kargo & Argo CD provider abstraction |
| `api.py` | REST API for Operator Console (Auth, RBAC, Profiles, Storage, Pause/Resume, Health, Releases) |
| `main.py` | Application wiring, background thread management (`reaper`, `poller`, Prometheus metrics) |

## Routing Model

1. **Admin UI is Single Source of Truth**: Capability tags (`oci`, `oci-dyn`, `winfotest`, `winfotest-dyn`, `winfo-runner`) are defined in the database profile catalog with their assigned runner group (`winfo-rg`), container image, and credential mounts.
2. **Simple Label Matching**: The poller reads requested labels from queued jobs, ignores generic labels (`self-hosted`, `linux`, `x64`), and matches against active configured capability tags.
3. **Deterministic Runner Naming**: `<actor>-<group>-<tag>-<timestamp>` (e.g. `productit-winfo-winfo-rg-oci-dyn-20260831-150259`), guaranteeing actor preservation up to GitHub's 64-character limit.
