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
3. GitHub App installed on the organisation with organisation permission **Self-hosted runners: Read and write**. Record App ID and installation ID, then place its private key at `infra/docker/secrets/github-app.pem`.
4. Organisation webhook subscribed only to **Workflow jobs**. Payload URL: `https://<controller-host>/github/webhook`. Set the same secret in GitHub and `infra/docker/.env`.
5. Public DNS and trusted TLS certificate for the webhook URL. GitHub must be able to reach TCP 443.
6. Docker and Docker Compose on `winfodevops01`. Not required on the development machine.
7. Existing authentication files owned by Linux user `oci` under `/home/oci` on `winfodevops01`.
8. Application workflows must request a custom group and unique labels. See `examples/`.

Do not add dynamic runners to the default runner group. The runner entrypoint always passes `--runnergroup`.
