# Security

## Trust boundaries

```
Controller container    <- trusted. Holds the GitHub App key, the webhook
                            secret, the database password, and the Docker
                            socket (needs it to create runner containers).

Dynamic runner container <- NOT trusted. Runs arbitrary workflow code. Gets
                            no Docker socket, no admin API token, no
                            controller secrets - only the credentials its
                            profile explicitly lists, and only if present.

Frontend container       <- serves static files and proxies /api with the
                            caller's own bearer token. Holds no secrets of
                            its own.
```

## What's enforced today

- **Webhook**: HMAC-SHA256 verified before the body is parsed
  (`app/webhook.py::verify_signature`); invalid or missing signatures get a
  401 with nothing echoed back.
- **Docker socket is not mounted into dynamic runners.** It was in the
  original PoC; that made any workflow job host-root-equivalent. The
  controller keeps it (it has to, to create containers); runners never see
  it, and `cap_drop: [ALL]` + `no-new-privileges` are also set on every
  runner container.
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
- **Admin API fails closed.** Every mutating route (`PUT /api/capacity`,
  `PUT/DELETE /api/schedules`, `POST /api/cleanup/run`) requires
  `Authorization: Bearer <ADMIN_API_TOKEN>`; an unset token returns 503
  rather than allowing anonymous writes. The frontend hiding a button is not
  authorization - the backend is where this is enforced.
- **Redaction is server-side**, on both write and read
  (`app/redact.py`): PEM blocks, `gh?_`/`github_pat_` tokens, AWS key ids,
  JWTs and hex signatures are stripped from execution logs, the audit log,
  and every API response - including raw container stdout, which routinely
  echoes tokens, before it's archived.
- **Secrets never reach Git, an image, or a build arg.** `deploy.yml` writes
  them straight to `infra/docker/secrets/` and `infra/docker/.env` on the
  host (`docs/GITHUB_APP.md` §4); `infra/scripts/render-env.sh` passes
  values through the environment, never argv, so they don't appear in `ps`
  on a runner other jobs might share.
- **PostgreSQL migrations are additive only.** No `DROP` anywhere in
  `app/database.py`; a redeploy is a no-op against an up-to-date schema.

## Known, deliberate MVP limitations

- `/healthz` and the Prometheus port are unauthenticated. No admin surface
  exists there to protect yet.
- TLS is a deployment-layer concern (NGINX in `infra/nginx/`), not yet
  wired up. The application does not assume plain HTTP anywhere that would
  make adding it later awkward.
- The controller itself is a single trust domain - no per-operator
  authorization beyond "holds the admin token." Fine for an MVP with one
  operations team; would need real accounts for a larger one.
