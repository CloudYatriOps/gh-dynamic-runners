# Security

## Trust boundaries

```
Controller container    <- trusted. Holds the GitHub App key, the database
                            password, and the Docker socket (needs it to create
                            runner containers). Outbound polling only.

Dynamic runner container <- NOT trusted. Runs arbitrary workflow code. Gets
                            no Docker socket, no admin API token, no
                            controller secrets - only the credentials its
                            profile explicitly lists, and only if present.

Frontend container       <- serves static files and proxies /api with the
                            caller's own bearer token. Holds no secrets of
                            its own.
```

## What's enforced today

- **Outbound-Only Polling**: The controller polls GitHub APIs outbound using GitHub App installation tokens, eliminating all inbound webhook attack surfaces.
- **Role-Aware Password Expiration Policy**:
  - **ADMIN Accounts**: Passwords expire every 1 hour (`password_expires_at = now() + 3600s`). Upon expiration, the administrator must change their password via the UI, self-service SMTP reset, or the break-glass recovery CLI.
  - **READ and AUDIT Accounts**: Passwords do not expire automatically (`password_expires_at = NULL`). They remain valid indefinitely unless an administrator explicitly enables `force_reset=true`.
  - **Session Isolation**: Server-side UI sessions (`ui_sessions`) maintain an independent 1-hour session lifetime separate from password expiration.
- **Break-Glass Local Admin Recovery**: Emergency access recovery CLI (`python -m app.admin_recovery`) allows authorized operators with container shell access to recover administrator access when passwords have expired and SMTP is unavailable, without storing or logging plaintext secrets.
- **First-Run Bootstrap**: Dynamic setup flow accessible only when 0 active admin accounts exist. Once created, the bootstrap endpoint permanently returns 403 Forbidden.
- **Docker socket access & Buildx capability.** To support container build workflows
  (e.g., `docker/build-push-action`, `docker buildx`) without modifying user workflows,
  the Docker socket (`/var/run/docker.sock`) is mounted when available on the host.
  In-container passwordless `sudo` is supported for standard step operations
  (package installation, resolv.conf fixes, environment setup).
- **Runner provisioning uses JIT config**, not a long-lived registration
  token in a plain env var. The blob is single-use and scoped to one
  resolved, GitHub-validated runner group. See
  `docs/adr/0002-runner-group-routing.md`.
- **Runner groups are never created by the controller.** A workflow's
  requested group is checked against `GET /orgs/{org}/actions/runner-groups`
  and rejected (`unknown_runner_group`) if it doesn't already exist -
  runner groups are a GitHub access-control boundary the controller reads,
  never writes.
- **Credentials are per-profile and presence-gated.** A profile only
  receives the credentials it lists; a missing optional one is skipped
  (other jobs are unaffected), a missing required one fails only that job.
  Nothing is baked into an image or a Dockerfile.
- **RBAC Server-Side Authorization**: Fine-grained permissions (`READ`, `AUDIT`, `ADMIN`)
  are enforced on every mutating and query API route server-side.
- **Redaction is server-side**, on both write and read
  (`app/redact.py`): PEM blocks, `gh?_`/`github_pat_` tokens, AWS key ids,
  JWTs and hex signatures are stripped from execution logs, the audit log,
  and every API response - including raw container stdout, which routinely
  echoes tokens, before it's archived.
- **Secrets never reach Git, an image, or a build arg.** The Deploy workflow
  streams them to the server over SSH as command input, never as arguments,
  and `infra/scripts/remote-deploy.sh` writes them to `<DEPLOY_PATH>/.env`
  and `<DEPLOY_PATH>/secrets/` with mode 600/400 (see `docs/DEPLOYMENT.md`,
  section 8).
- **PostgreSQL migrations are additive only.** No `DROP` anywhere in
  `app/database.py`; a redeploy is a no-op against an up-to-date schema.
- **Stored credential content is encrypted at rest** (AES-256-GCM, per-purpose keys derived from `APP_MASTER_KEY` with HKDF) and is never returned by any API. Console sessions are HttpOnly cookies; nothing is kept in browser storage. See `docs/DEPLOYMENT.md`, sections 16 and 19, for key backup.

