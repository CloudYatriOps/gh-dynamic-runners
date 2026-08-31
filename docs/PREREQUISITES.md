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
   **Self-hosted runners: Read and write** and **Actions: Read**.
4. Repository secrets set in GitHub Actions (`docs/GITHUB_APP.md`): the App's
   ID, installation ID, private key PEM, database password, and admin API token.
5. Docker and Docker Compose on `winfodevops01`.
6. Application workflows request dynamic runners using configured capability tags
   such as `runs-on: [oci-dyn]`, `[winfotest-dyn]`, or `[winfo-runner]`.
