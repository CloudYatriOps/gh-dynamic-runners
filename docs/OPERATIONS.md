# Operations

All of this runs on `winfodevops01`. Routine work goes through GitHub Actions;
direct host access is for emergencies.

## Endpoints

- Health: `curl http://127.0.0.1:8889/healthz | jq .`
- Platform status: `curl http://127.0.0.1:8889/api/status | jq .`
- Frontend console: `http://127.0.0.1:8089`
- Prometheus metrics: `http://127.0.0.1:9999/metrics`

## Routine tasks

| Task | How |
|---|---|
| Deploy or update the platform | run `.github/workflows/deploy.yml` (or push to `main`) |
| Inspect the host read-only | run `.github/workflows/remote-discovery.yml`, download the artifact |
| Rebuild runner images | run `.github/workflows/build-runner-images.yml`; images land in GHCR and the job summary reports their size |
| Change runner capacity | Configuration tab in the console, or `PUT /api/capacity` |
| Change idle cleanup | Cleanup tab, or `PUT /api/schedules` |
| Run cleanup immediately | Cleanup tab "Run cleanup now", or `POST /api/cleanup/run` |
| Add a runner group | create the group in GitHub, grant repo access, use both `runs-on.group: <name>` and the `dynamic-group-<name>` label. No code or config change needed - see `docs/adr/0002-runner-group-routing.md`. |
| Tune a group's capacity/profile | add an entry under `groups:` in `config/runners.yml` on the host, then redeploy |

## Containers

- Controller logs: `docker logs -f gh-dynamic-runners-controller`
- Live runners: `docker ps --filter label=gh-dynamic-runner.managed=true`
- PostgreSQL: `docker exec -it gh-dynamic-runners-postgres psql -U runners -d runners`

## Execution logs

Per-execution, classified, redacted, under `LOG_HOST_PATH`:

```
executions/YYYY/MM/DD/<execution_id>/
  metadata.json  webhook.log  provisioning.log  runner.log  cleanup.log
```

Viewable in the console's Executions tab, or via
`GET /api/executions/<id>/logs`. Redaction is applied server-side on both write
and read.

## Capacity ceilings

`max_runners_total` in `config/runners.yml` is the global cap. Per-group limits
come from `groups:`, and a group with no entry uses `defaults`. Database
overrides written through the API take precedence over YAML, so capacity can be
retuned without a redeploy. Jobs beyond capacity stay queued in GitHub.

## Break-Glass Emergency Admin Recovery

If all administrator passwords have expired and SMTP is unavailable or not yet configured:

1. Connect to the controller container shell (or execute on host via Docker):
   ```bash
   docker exec -it gh-dynamic-runners-controller python -m app.admin_recovery --username admin --yes
   ```
2. The recovery utility:
   - Generates a high-entropy temporary password (PBKDF2-SHA256 hashed into database).
   - Sets `force_reset=true` with a 1-hour expiration.
   - Invalidates all existing active sessions for that user.
   - Records an immutable audit log event (`break_glass_admin_recovery`).
   - Displays the temporary password once to the operator terminal.
3. Sign in immediately at `https://gha.winfosolutions.com` and set your new password when prompted.

## SMTP Configuration for Password Resets

To enable self-service password reset emails, supply the standard SMTP environment variables in `infra/docker/.env`:
- `SMTP_HOST`: Mail relay hostname (e.g. `smtp.office365.com` or internal relay)
- `SMTP_PORT`: Port (default `587`)
- `SMTP_USERNAME`: SMTP user
- `SMTP_PASSWORD`: SMTP password
- `SMTP_FROM`: Sender address (default `noreply@winfosolutions.com`)
- `SMTP_USE_TLS`: `true` (enables STARTTLS)

## What NOT to run

Never run these against this deployment — they destroy persistent state:

```
docker volume rm gh-dynamic-runners-postgres-data
docker volume prune
docker system prune -a
terraform destroy
DROP DATABASE / DROP SCHEMA CASCADE
```

Migrations are forward-only and additive; there is no destructive path in
`backend/controller/app/database.py`.

