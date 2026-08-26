# Troubleshooting

- Job remains queued: verify webhook delivery, group access policy, labels, controller capacity and runner image availability.
- Webhook 401: `WEBHOOK_SECRET` differs from GitHub or proxy removed `X-Hub-Signature-256`.
- Runner goes to default group: `RUNNER_GROUP` was empty or group did not exist. This package rejects unsupported group labels.
- CLI authentication fails: confirm the required file exists in `/home/oci`, its referenced key paths remain valid inside the container, and the mount toggle is enabled.
- Docker build fails: verify `/var/run/docker.sock` is mounted and the container's runner user can access it.
- App authentication fails: verify App ID, installation ID, private key and organisation permissions.
