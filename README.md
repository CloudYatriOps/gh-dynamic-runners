# Winfo GitHub Dynamic Runners

Production-oriented, Docker-based autoscaling for GitHub Actions on `winfodevops01`, without Kubernetes.

## Included

- HMAC-validated `workflow_job` webhook controller
- GitHub App authentication, with PAT fallback for bootstrap
- Ephemeral runner containers
- Custom runner groups: `winfotest`, `psai`, `oci`
- Unique label routing and optional image routing
- Platform and security runner images
- Terraform example for runner groups
- Existing `/home/oci` authentication mounts
- Capacity controls, duplicate webhook protection, stale runner cleanup
- Structured logs, archived runner logs and Prometheus metrics
- Bootstrap deployment workflow and validation workflow
- NGINX example and full operational documentation

## Start here

1. Read `docs/PREREQUISITES.md`.
2. Create the GitHub App and its webhook (on the App itself, not a separate
   organisation webhook — see `docs/adr/0001-bootstrap-runtime-architecture.md`).
3. Add the four `CONTROLLER_GITHUB_APP_*` / `CONTROLLER_WEBHOOK_SECRET`
   repository secrets described in `docs/DEPLOYMENT.md`.
4. Push to `main`, or run `.github/workflows/deploy.yml` via
   `workflow_dispatch`. It deploys everything on the existing bootstrap
   runner already installed on `winfodevops01` — no SSH required.
5. Test the workflows in `examples/`.

## Workflow routing

```yaml
runs-on:
  group: winfotest
  labels: [winfo-dynamic, winfo-group-winfotest, linux, docker, oci-tools]
```

The job first queues in GitHub. The webhook causes the controller to create a runner in the requested group. GitHub then assigns the waiting job to the new runner.
