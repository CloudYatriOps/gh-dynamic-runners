# Prerequisites

1. Existing organisation runner on `winfodevops01`, labelled `oci-bootstrap`, only for deploying this controller.
2. Organisation runner groups `winfotest`, `psai`, and `oci`. Restrict each group to selected private repositories.
3. GitHub App installed on the organisation with organisation permission **Self-hosted runners: Read and write**. Record App ID and installation ID, then place its private key at `secrets/github-app.pem`.
4. Organisation webhook subscribed only to **Workflow jobs**. Payload URL: `https://<controller-host>/github/webhook`. Set the same secret in GitHub and `.env`.
5. Public DNS and trusted TLS certificate for the webhook URL. GitHub must be able to reach TCP 443.
6. Docker and Docker Compose on `winfodevops01`.
7. Existing authentication files owned by Linux user `oci` under `/home/oci`.
8. Application workflows must request a custom group and unique labels. See `examples/`.

Do not add dynamic runners to the default runner group. The runner entrypoint always passes `--runnergroup`.
