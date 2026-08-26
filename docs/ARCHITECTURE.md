# Architecture

```text
Developer / Claude
        |
        | git push
        v
GitHub Actions (deploy.yml)
        |
        | runs on the EXISTING static bootstrap runner
        v
winfodevops01: Docker Engine, PostgreSQL, controller, frontend
        |
        | workflow_job (queued/in_progress/completed) webhook, HMAC-verified
        v
Dynamic Runner Controller
        |
        +--> GitHub App: installation token, runner-group lookup, JIT config
        +--> PostgreSQL: execution record, audit, capacity, schedules
        +--> Docker: ephemeral runner container (no socket, no cloud CLIs
        |            bundled by default, credentials mounted per-profile)
        v
Ephemeral runner registers, GitHub assigns the job, job executes,
runner exits, container reaped, execution/logs remain queryable.

Frontend (nginx, static) --proxies /api--> Controller
```

The controller is not a runner and never provisions itself into a runner
group - `docs/adr/0001-bootstrap-runtime-architecture.md` §G. It validates
the webhook signature, deduplicates deliveries (database-backed, survives a
restart), resolves group/profile from labels against `config/runners.yml`
and GitHub's live runner-group list, provisions via JIT config (not a
long-lived registration token), and reaps exited/stale/idle containers on a
background loop plus operator-configured schedules.

## Module layout (`backend/controller/app/`)

Acyclic by construction:
`platform_config` → `metrics` → `github_client` → `routing` → `runners` →
`webhook`/`api` → `main`. Verified with Graphify at every structural change
- no import cycles.

| Module | Responsibility |
|---|---|
| `platform_config.py` | env-based `Settings`, YAML-based `PlatformConfig` (groups/profiles/credentials), logger |
| `routing.py` | pure label → (validated GitHub group, Docker profile) resolution; credential planning |
| `github_client.py` | App JWT → installation token (cached); runner-groups list; JIT config; org runner list/delete |
| `runners.py` | lazy Docker client; provisioning; reaper; orphan reconciliation; idle cleanup |
| `database.py` | connection pool; forward-only migrations; executions/audit/capacity/schedules |
| `execution_log.py` | per-execution classified, redacted log files |
| `redact.py` | key-name and value-shape secret redaction, used on every write and read |
| `webhook.py` | `/github/webhook` - signature, dedup, routes to `runners.start_runner` |
| `api.py` | operator API the frontend consumes; admin routes fail closed without a token |
| `main.py` | Flask app wiring, background lifecycle (metrics port, reaper thread) |

## Routing model

Labels are the only signal GitHub gives a webhook-driven controller at queue
time - it never exposes the requested runner group. Full rationale and the
validation model: `docs/adr/0002-runner-group-routing.md`. Concrete
group/label/profile contract for this deployment: `docs/CONFIGURATION.md`.
