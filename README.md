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
2. Create runner groups and GitHub App.
3. Configure `infra/docker/.env` and `infra/docker/secrets/github-app.pem` on `winfodevops01`.
4. Run `infra/scripts/preflight.sh` and `infra/scripts/build-images.sh`.
5. Start with `docker compose -f infra/docker/docker-compose.yml up -d`.
6. Configure the organisation webhook.
7. Test the workflows in `examples/`.

## Workflow routing

```yaml
runs-on:
  group: winfotest
  labels: [winfo-dynamic, winfo-group-winfotest, linux, docker, oci-tools]
```

The job first queues in GitHub. The webhook causes the controller to create a runner in the requested group. GitHub then assigns the waiting job to the new runner.
