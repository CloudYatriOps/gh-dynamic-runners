# Troubleshooting

- **Job stays queued forever, no error anywhere**: the controller resolves a
  group-less `runs-on: [self-hosted, winfo-runner]` by asking GitHub which
  group is `default: true` and placing the runner there, so this should no
  longer happen from a group mismatch. If it does, check the execution log
  for which `github_group_id` the runner was actually placed in
  (`GET /orgs/{org}/actions/runner-groups` to cross-check) - a stale 60s
  cache entry (`app.runners.known_runner_groups`) right after changing which
  group is default is the only window where this can lag, and it clears
  itself within a minute.
- **`unknown_runner_group` in the execution/webhook log**: the job's
  `dynamic-group-<name>` label (or `default_group` in `config/runners.yml`)
  names a group that doesn't exist, or that this GitHub App installation
  can't see. Compare against `GET /orgs/{org}/actions/runner-groups` -
  `docs/adr/0002-runner-group-routing.md`.
- **`missing_dynamic_label`**: the job's `runs-on` doesn't include
  `winfo-runner` (or whatever `dynamic_label` is set to in
  `config/runners.yml`). Working as intended - this is what keeps the
  bootstrap runner's own jobs from being treated as dynamic-runner targets.
- **`missing_group_label`**: no group label present, `default_group` is
  unset (the shipped default), and GitHub reports no group with
  `default: true` for this org. This shouldn't happen - every org has
  exactly one default group - so it points at a GitHub API/permission
  problem in the `GET /orgs/{org}/actions/runner-groups` call itself, not a
  config gap.
- **Webhook 401**: `CONTROLLER_WEBHOOK_SECRET` differs from the secret
  configured on the GitHub App's own webhook settings (not an organisation
  webhook - see `docs/GITHUB_APP.md`).
- **`/api/status` shows `github_app.connected: false`**: a `ConfigError`
  means App ID / installation ID / private key path is wrong; anything else
  means GitHub rejected the credentials - check the App is still installed
  and its permissions weren't revoked.
- **`missing_required_credentials` on an otherwise-fine job**: the profile
  lists a credential under `required_credentials` whose `source` path
  (`config/runners.yml`, expanded from `HOST_HOME`) doesn't exist on
  `winfodevops01`. Run `.github/workflows/remote-discovery.yml` to see what's
  actually present under the host's credential directories.
- **Runner image pull fails**: confirm `build-runner-images.yml` has run at
  least once and the bootstrap runner can authenticate to `ghcr.io/<org>` -
  `docs/DEPLOYMENT.md`.
- **PostgreSQL connection refused right after deploy**: `deploy.yml` waits
  on the container healthcheck before starting the controller; if it's still
  failing, check `docker compose -f infra/docker/docker-compose.yml logs postgres`
  on the host via a follow-up workflow run, not SSH.
- **A required credential exists but isn't mounted**: check `target` in
  `config/runners.yml` matches any absolute paths baked into the credential
  files themselves - see the `IMPORTANT` note in `config/runners.example.yml`.
