# Release Checkpoints

This document records formal architectural milestones and release verification baselines for the WinfoSolutions Dynamic GitHub Runners platform.

---

## Baseline: `v0.0.1-pre-polling`

- **Git Reference**: Tag `v0.0.1-pre-polling`
- **Commit**: `dd691ca01955b3332bd01704a4af461493e5e3db`
- **Branch Context**: `fix/oci-tag-only`
- **Architecture**: Inbound webhook architecture (pre-polling baseline)
- **Status & Safety Caveat**: 
  - This tag marks the last commit before controller-side GitHub API polling (`poller.py`) was introduced.
  - **NOT a verified public-LB E2E baseline**. The public Load Balancer was deleted before this tag was created; `gha.winfosolutions.com` resolves to the private LB (`10.210.2.124`). Because the public LB path is decommissioned, the inbound webhook path from public GitHub is intentionally no longer accessible.
  - Retained strictly for rollback, historical reference, and diff comparison.

---

## Architectural Milestone: Private-LB Outbound Polling Architecture

- **Introduced in**: Commit `abb898c44578f93f5fd31fdefa94def7631fd206`
- **Component**: `backend/controller/app/poller.py`
- **Key Architectural Properties**:
  - **Zero Inbound Dependency**: GitHub never initiates an inbound HTTP request to the private controller. The controller initiates outbound HTTPS queries to GitHub's REST API using GitHub App installation tokens (`list_installation_repos`, `list_queued_runs`, `list_jobs_for_run`).
  - **Network Isolation**: `gha.winfosolutions.com` routes through the private OCI Load Balancer (`10.210.2.124`). The controller runs safely within the private subnet without requiring any public ingress ports or public load balancer.
  - **Configurable Cadence**: Controlled by `CONTROLLER_POLL_ENABLED` (default: `true`) and `CONTROLLER_POLL_INTERVAL_SECONDS` (default: `15s`).
  - **Dedup & Idempotency**: Jobs are deduplicated against the PostgreSQL database (`executions` table via `database.find_execution_by_job`), ensuring a restart of the controller never provisions duplicate runners for a job already in flight.
  - **JIT Registration**: Dynamic runner registration continues using single-use Just-In-Time (JIT) tokens via `generate-jitconfig`, ensuring ephemeral runners register securely without long-lived registration tokens.

---

## Verification Evidence: Real E2E Polling Runs

Verification was conducted end-to-end on `fix/oci-tag-only` with live GitHub Actions:

| Run ID | Workflow | Trigger | Execution Outcome | Runner Creation & Assignment |
|---|---|---|---|---|
| `33301887665` | `Deploy Platform to winfodevops01` | `workflow_dispatch` | `success` (41s) | Platform redeployed with poller active |
| `33301941884` | `E2E - Dynamic Runner (winfo-rg)` | `workflow_dispatch` | `success` (48s) | Detected by poller -> runner spawned -> ONLINE -> job executed -> cleaned up |
| `33301949033` | `E2E - Dynamic Runner (winfo-rg)` | `workflow_dispatch` | `success` (38s) | Concurrent/rapid verification on private-LB polling architecture |

Both E2E runs proved the complete lifecycle:
1. Workflow and job queued in GitHub.
2. Background poller on `winfodevops01` detected queued job in installation repository within 15s.
3. JIT configuration generated, dynamic runner container launched (`gh-dynamic-runner-winfo-rg-*`).
4. Runner registered and appeared ONLINE in GitHub runner group `winfo-rg`.
5. GitHub assigned the queued job to the dynamic runner.
6. Job executed all verification steps (ephemeral checks, no Docker socket leak) and passed.
7. Container exited upon job completion and was cleanly reaped.

---

## Architectural Milestone: `v0.0.3-hardened-platform` (Private-LB + Outbound Polling + RBAC + First-Run Bootstrap)

- **Git Reference**: Tag `v0.0.3-hardened-platform`
- **Branch**: `fix/oci-tag-only`
- **Key Enhancements**:
  - **First-Run Bootstrap**: Automated setup page accessible only when no active administrator account exists. Permanently disables itself immediately once the primary admin is created.
  - **UI Authentication & Complete Shell Isolation**: Strict view gating ensuring unauthenticated users see only the login/bootstrap interface; no dashboard or sidebar is rendered in HTML.
  - **Role-Based Access Control (RBAC)**: Fine-grained permission model (`READ`, `AUDIT`, `ADMIN`) enforced server-side on every mutating and read API endpoint.
  - **Application Password Management**: Reusable server-side SMTP mailer (`app/mailer.py`) with STARTTLS, connection timeouts, and sanitized error reporting. Single-use, 1-hour expiring reset tokens stored as SHA-256 hashes.
  - **Deprecation of Privileged GitHub Password Workflow**: Removed `.github/workflows/regenerate-password.yml` to prevent privileged secret-extraction paths through GitHub Actions.
  - **Outbound Polling Architecture**: 100% outbound HTTPS polling via GitHub App installation tokens, eliminating all inbound webhook requirements.
  - **E2E Live Verification**: Confirmed via multiple concurrent GitHub Actions runs (`33305765737`, `33305768571`).

---

## Architectural Milestone: `v0.0.4-pure-polling-verified` (Decommissioned Inbound Webhook Dependencies & Outbound Polling Hardened)

- **Git Reference**: Tag `v0.0.4-pure-polling-verified`
- **Branch**: `fix/oci-tag-only`
- **Key Enhancements & Verification**:
  - **Inbound Webhook Independence**: Made `WEBHOOK_SECRET` fully optional; platform starts and operates purely via outbound REST polling.
  - **Zero PAT Runtime Footprint**: Verified zero runtime dependence on personal access tokens; all runner registrations and poll queries authenticated via GitHub App private key JWTs (`RS256`).
  - **Multi-Group Isolation Verified**: Formalized deterministic runner-group resolution contract (`runs-on: [self-hosted, winfo-runner]` with `dynamic-group-<name>` label support) and verified multi-group routing logic in test suite.
  - **Database Migration Integrity**: Tested and verified schema migrations (versions 1, 2, 3) from zero against clean environments.
  - **Live Verification Proof**: Concurrent dynamic runner executions passed on GitHub Actions (Runs `33307895160`, `33307898595`).

---

## Architectural Milestone: `v0.0.5-break-glass-recovery` (Break-Glass Local Admin Recovery & Forced Password Rotation)

- **Git Reference**: Tag `v0.0.5-break-glass-recovery`
- **Branch**: `fix/oci-tag-only`
- **Key Enhancements & Verification**:
  - **Local Break-Glass Admin Recovery CLI**: Implemented `python -m app.admin_recovery` enabling authorized operators with container/host shell access to recover administrator access when passwords have expired and SMTP is unavailable.
  - **Cryptographic Security**: Generates high-entropy random temporary passwords (PBKDF2-SHA256 hashed into PostgreSQL), sets `force_reset=true` (1-hour expiry), reaps existing user sessions, and writes an audit trail without logging or storing plaintext secrets.
  - **Forced Password Rotation UI**: Frontend modal automatically prompts and requires immediate password rotation on login when `force_reset=true`.
  - **SMTP Configuration Diagnostics**: Documented and sanitized SMTP relay configuration (`SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_USE_TLS`).
  - **Regression Test Coverage**: 40/40 passing unit and security tests in test suite (`pytest backend/controller/tests/`).
  - **Live Deployment Verified**: Deployed to `winfodevops01` via GitHub Actions workflow run `33313950171`.


