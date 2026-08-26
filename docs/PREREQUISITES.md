# Prerequisites

This project spans two machines with different roles:

- **Development machine** — where this repository is edited, tested and
  pushed. Needs git, Python/uv, and a GitHub CLI login. It does **not** run
  Docker, and a missing local Docker daemon is not a defect.
- **`winfodevops01`** — the runtime/integration host. Docker Engine,
  PostgreSQL, the controller, runner images and ephemeral runner containers
  all run here, never on the development machine.

1. Existing organisation runner on `winfodevops01`, labelled `oci-bootstrap`, only for deploying this controller.
2. Organisation runner groups `winfotest`, `psai`, and `oci`. Restrict each group to selected private repositories.
3. GitHub App installed on the organisation with organisation permission **Self-hosted runners: Read and write**. Record App ID, installation ID and private key as the `CONTROLLER_GITHUB_APP_*` repository secrets — see `docs/DEPLOYMENT.md`.
4. Webhook configured **on the GitHub App itself** (Developer settings → your App → Webhook), not a separate organisation webhook — one webhook URL/secret then covers every repository the App is installed on. Subscribe to **Workflow jobs** only. Payload URL: `https://<controller-host>/github/webhook`. Set the same secret as the `CONTROLLER_WEBHOOK_SECRET` repository secret. Rationale: `docs/adr/0001-bootstrap-runtime-architecture.md` section F.
5. Public DNS and trusted TLS certificate for the webhook URL. GitHub must be able to reach TCP 443.
6. Docker and Docker Compose on `winfodevops01`. Not required on the development machine.
7. Existing authentication files owned by Linux user `oci` under `/home/oci` on `winfodevops01`.
8. Application workflows must request a custom group and unique labels. See `examples/`.

Do not add dynamic runners to the default runner group. The runner entrypoint always passes `--runnergroup`.
