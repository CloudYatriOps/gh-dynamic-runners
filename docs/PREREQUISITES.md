# Prerequisites

This project spans two machines with different roles:

- **Development machine** — where this repository is edited, tested and
  pushed. Needs git, Python/uv, and a GitHub CLI login. It does **not** run
  Docker, and a missing local Docker daemon is not a defect.
- **`winfodevops01`** — the runtime/integration host. Docker Engine,
  PostgreSQL, the controller, runner images and ephemeral runner containers
  all run here, never on the development machine.

1. Existing organisation runner on `winfodevops01`, labelled `OCI`,
   used only to deploy this controller (`.github/workflows/deploy.yml` /
   `remote-discovery.yml` / `build-runner-images.yml` all run on it). It is
   never a target of the Dynamic Runner Controller itself - see
   `docs/adr/0001-bootstrap-runtime-architecture.md` §G.
2. Organisation runner group **`winfo-rg`**, restricted to the intended
   private repositories. It does **not** need to be marked as the
   organisation's default runner group - the controller discovers whichever
   group GitHub itself reports as `default: true` at request time and places
   runners there. `docs/GITHUB_APP.md` §3 explains the mechanism.
3. GitHub App installed on the organisation with organisation permission
   **Self-hosted runners: Read and write** (only that - no Contents,
   Packages, Administration or Members access). Full checklist including
   exact endpoints called: `docs/GITHUB_APP.md`.
4. Webhook configured **on the GitHub App itself**, not a separate
   organisation webhook. Subscribe to **Workflow job** only. Payload URL:
   `https://<controller-host>/github/webhook`.
5. Six repository secrets set (`docs/GITHUB_APP.md` §4): the App's
   ID/installation ID/private key, the webhook secret, the database
   password, and the admin API token. Never guessed, never invented - each
   comes from an actual GitHub-side value or `openssl rand -hex 32`.
6. Public DNS and trusted TLS certificate for the webhook URL. GitHub must
   be able to reach TCP 443 on `winfodevops01`.
7. Docker and Docker Compose on `winfodevops01`. Not required on the
   development machine.
8. Application workflows request the dynamic runner with
   `runs-on: [self-hosted, winfo-runner]` - see `docs/CONFIGURATION.md`.
   Adding a second group later needs a config change, never a Python one.

Runner groups are a GitHub access-control boundary the controller only ever
reads (`GET /orgs/{org}/actions/runner-groups`) - it never creates one, so
step 2 must happen in GitHub before any workflow using `winfo-runner` can
succeed.
