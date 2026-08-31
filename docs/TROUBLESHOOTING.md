# Troubleshooting

- **Job stays queued, no runner created**:
  1. Check if the capability tag requested by the workflow (e.g. `oci-dyn`) matches an active profile in the Admin UI (`/api/profiles`).
  2. Verify if Provisioning is **Paused** in the Admin Console or via `/api/platform/provisioning`.
  3. Ensure the controller poller is active: `docker logs gh-dynamic-runners-controller`.
- **`no_matching_capability_tag` in execution logs**: The job requested labels that are not configured on any active runner profile. Add the capability tag to a profile in the Admin Console.
- **`/api/status` shows `github_app.connected: false`**: App ID, installation ID, or private key PEM is incorrect or the App installation permissions were modified.
- **`missing_required_credentials` on an otherwise-fine job**: The profile lists a required credential whose source path is missing on the host (`winfodevops01`). Check the host path or make the credential optional in the profile.
- **Runner image pull fails**: Confirm `.github/workflows/build-runner-images.yml` has run and the runner host can pull from `ghcr.io`.
- **PostgreSQL connection refused**: Check database container health: `docker compose -f infra/docker/docker-compose.yml logs postgres`.
- **Storage Warning / High Disk Usage**: Check `/api/platform/storage` and trigger stale resource cleanup via the Admin Console Storage widget or `POST /api/platform/storage/cleanup`.
