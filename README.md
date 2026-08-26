# GitHub Dynamic Runner Platform

Generic, security-first, ephemeral Docker runners for GitHub Actions on
`winfodevops01`, without Kubernetes. Deployed entirely through GitHub Actions
- no SSH, no local Docker, no manual server steps for normal operation.

## Included

- GitHub App authentication (no PAT path) with cached, auto-refreshed
  installation tokens
- HMAC-verified `workflow_job` webhook: `queued`/`in_progress`/`completed`,
  idempotent, correlated by execution ID
- JIT runner provisioning - no long-lived registration token ever reaches a
  container
- Generic runner group/label/profile routing, validated against GitHub's own
  runner-groups API before anything is created - never trusted from a label,
  never auto-created (`docs/adr/0002-runner-group-routing.md`)
- PostgreSQL: execution records, audit log, capacity/cleanup schedules,
  forward-only additive migrations
- Per-execution, redacted, classified logs (webhook/provisioning/runner/
  execution/cleanup) under an operator-chosen host path
- Credential isolation: per-profile, presence-gated, missing-optional never
  blocks unrelated jobs
- Minimal GHCR-published runner image (no Docker socket, no cloud CLIs
  bundled in by default)
- Six-view operator console (dashboard, runners, executions, configuration,
  cleanup, audit)
- GitHub Actions-driven deployment on the existing bootstrap runner, plus a
  read-only remote-discovery workflow - `docs/adr/0001-bootstrap-runtime-architecture.md`

## Start here

1. Read `docs/PREREQUISITES.md`.
2. Create the GitHub App, install it, create the `winfo-rg` runner group and
   mark it as the org's default - `docs/GITHUB_APP.md`.
3. Set the six `CONTROLLER_*` repository secrets - `docs/GITHUB_APP.md` §4.
4. Push to `main`, or run `.github/workflows/build-runner-images.yml` then
   `deploy.yml` via `workflow_dispatch`. Everything runs on the existing
   bootstrap runner already installed on `winfodevops01` - `docs/DEPLOYMENT.md`.
5. Run `.github/workflows/e2e-dynamic-runner.yml` to confirm end to end.

## Workflow routing

```yaml
runs-on: [self-hosted, winfo-runner]
```

That's the entire contract an application workflow needs - no group, no
profile, no internal Docker detail. The webhook causes the controller to
create an ephemeral runner in `winfo-rg`; GitHub assigns the waiting job to
it. Full model, including how a second group works later with zero
controller code change: `docs/CONFIGURATION.md`.

## Documentation

`docs/adr/` (architecture decisions) · `GITHUB_APP.md` · `CONFIGURATION.md` ·
`DEPLOYMENT.md` · `RUNNER_PROFILES.md` · `LOGGING.md` · `SECURITY.md` ·
`OPERATIONS.md` · `PREREQUISITES.md` · `TROUBLESHOOTING.md`
