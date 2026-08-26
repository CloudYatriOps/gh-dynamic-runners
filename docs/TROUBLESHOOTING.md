# Troubleshooting

- **Job stays queued forever, no error anywhere**: almost always `winfo-rg`
  isn't marked as the organisation's default runner group. A group-less
  `runs-on: [self-hosted, winfo-runner]` only matches GitHub's own default
  group - the controller can place the runner in `winfo-rg` correctly and
  GitHub will still never assign the job to it. Organisation settings →
  Actions → Runner groups → confirm `winfo-rg` shows as default. See
  `docs/GITHUB_APP.md` §3.
- **`unknown_runner_group` in the execution/webhook log**: the job's
  `dynamic-group-<name>` label (or `default_group` in `config/runners.yml`)
  names a group that doesn't exist, or that this GitHub App installation
  can't see. Compare against `GET /orgs/{org}/actions/runner-groups` -
  `docs/adr/0002-runner-group-routing.md`.
- **`missing_dynamic_label`**: the job's `runs-on` doesn't include
  `winfo-runner` (or whatever `dynamic_label` is set to in
  `config/runners.yml`). Working as intended - this is what keeps the
  bootstrap runner's own jobs from being treated as dynamic-runner targets.
- **`missing_group_label`**: no group label present AND `default_group` is
  unset AND GitHub reports no group with `default: true` for this org - the
  last case shouldn't happen (every org has one), so this usually means
  `default_group` was cleared without a replacement group being marked
  default in GitHub.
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
