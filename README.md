# GitHub Dynamic Runner Platform

Generic, security-first, ephemeral Docker runners for GitHub Actions on
`winfodevops01`, without Kubernetes. Deployed entirely through GitHub Actions
- no SSH, no local Docker, no manual server steps for normal operation.

## Architecture Highlights

- **Private LB & Outbound Polling**: `gha.winfosolutions.com` routes through the private OCI Load Balancer (`10.210.2.124`). The controller runs safely within the private subnet and polls GitHub's REST APIs outbound every 15s using GitHub App installation tokens, eliminating all inbound webhook dependencies.
- **First-Run Bootstrap & UI Authentication**: Complete UI view isolation and first-run admin creation flow. Once the primary administrator is created, bootstrap is permanently disabled.
- **Role-Based Access Control (RBAC)**: Fine-grained permissions (`READ`, `AUDIT`, `ADMIN`) enforced server-side across all endpoints.
- **Application Password Management**: Single-use SHA-256 hashed reset tokens and secure server-side SMTP mailer with TLS and sanitized error handling.
- **JIT Dynamic Runner Provisioning**: Single-use Just-In-Time tokens via `generate-jitconfig` - ephemeral runners register securely without long-lived registration tokens.
- **Generic Routing & Discovery**: Discovers runner groups live from GitHub (`winfo-rg`) and routes jobs matching `runs-on: [self-hosted, winfo-runner]`.
- **PostgreSQL Persistence**: Execution lifecycle tracking, audit logs with GitHub actor attribution, capacity overrides, and cleanup schedules.
- **Hardened Runner Security**: No Docker socket leaks, dropped capabilities (`cap_drop: ALL`), and non-privileged containers.

## Workflow routing

```yaml
runs-on: [self-hosted, winfo-runner]
```

That's the entire contract an application workflow needs. The controller poller detects the queued job, provisions an ephemeral runner in `winfo-rg`, GitHub assigns the job, executes, and cleanly reaps the container upon completion. Full model: `docs/CONFIGURATION.md`.

## Documentation

`docs/RELEASE_CHECKPOINTS.md` · `docs/adr/` · `GITHUB_APP.md` · `CONFIGURATION.md` · `DEPLOYMENT.md` · `SECURITY.md` · `OPERATIONS.md`
