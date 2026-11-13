## What this release is

Dynamic Runners polls GitHub for queued jobs, starts one ephemeral self-hosted runner container per job on a Docker host, and removes it when the job ends. It includes an operator console (dashboard, runners, executions, configuration, users, cleanup, audit trail, in-app guide) and an optional release registry for other applications.

The full list of changes and the reason for each is in `CHANGELOG.md`.

## Install or upgrade

`docs/DEPLOYMENT.md` is the complete guide. In short: run **Build** on `main`, then run **Deploy** by hand with that Build's run ID and approve it in the `production` environment. Deploy pulls the exact image digests from the Build manifest; nothing is built on the server.

Database migrations run when the controller starts. They are forward-only and safe to re-run. If one does not apply, `/healthz` reports `degraded` with the schema version it has and the version it needs, and Deploy fails instead of reporting success.

## Changes in behaviour to check after upgrading

- **Elevated access is per profile.** Host Docker access and the controller's GitHub token are two settings on each runner profile, off for new profiles. Profiles that existed before the upgrade keep both. Turn them off on every profile that does not need them.
- **Runners get only their profile's credentials.** A credential is mounted only when the profile lists it as required or optional.
- **Capability matching fails closed.** A job must ask only for tags that belong to one active profile. Jobs with an unknown tag, or tags from two profiles, are rejected and shown on the Dashboard.
- **Sessions are cookies.** Everyone is signed out once after the upgrade. The first-run setup form is gone; a fresh installation gets its first administrator from `INITIAL_ADMIN_PASSWORD`.
- **Sign-in is rate limited** after repeated failures (five per account and address within 15 minutes).
- **Credential content is encrypted at rest.** Existing content is encrypted on first start. Back up `state/secrets.env`; without `APP_MASTER_KEY` encrypted content cannot be recovered.
- **Password reset no longer locks anyone out.** Reset emails a single-use code and leaves the current password working until it is used. Without email, an administrator sets a temporary password.
- **Cleanup leaves working runners alone.** Stale and idle cleanup ask GitHub which runners are executing a job. Exit codes are recorded; a runner that exits non-zero is recorded as failed.

## Security notes

- Runners are untrusted. Without the host Docker setting a runner container has no access to the Docker socket, and the controller is the only component that holds it.
- The console is served over HTTPS by Caddy. The controller and the database are not reachable from outside the Compose network.
- Runners have passwordless `sudo` inside their own container, as GitHub-hosted runners do.
- `/healthz` is unauthenticated and returns status, version and whether the database, Docker and the GitHub App are reachable, and nothing else.

## Rolling back

Run Deploy with the previous Build's run ID. Migrations are additive, so the previous controller runs against the newer schema.

## Known limitations

- The images are built for `linux/amd64` only.
- The runner image must stay on the host between deployments; `docker image prune -a` removes it, and Deploy must be run again.
- A job label matches a profile only when every non-generic label is a tag of that one profile.
- Live state on the Releases page comes from a configured provider. With none connected, environment state is shown as unknown.
- The console has been checked in a real browser against stubbed API responses that follow the real contracts, and by automated tests against PostgreSQL, not yet end to end against a running controller with Docker.
