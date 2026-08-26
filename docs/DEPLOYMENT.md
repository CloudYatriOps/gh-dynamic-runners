# Deployment

Everything below runs on `winfodevops01` — the designated Docker/PostgreSQL
runtime host. Nothing in this file should be run on a developer machine.

```bash
sudo mkdir -p /opt/winfo-github-dynamic-runners
sudo chown -R oci:oci /opt/winfo-github-dynamic-runners
cd /opt/winfo-github-dynamic-runners
cp infra/docker/.env.example infra/docker/.env
chmod 600 infra/docker/.env
chmod 700 infra/docker/secrets
# copy GitHub App PEM to infra/docker/secrets/github-app.pem
chmod 600 infra/docker/secrets/github-app.pem
./infra/scripts/preflight.sh
./infra/scripts/build-images.sh
docker compose -f infra/docker/docker-compose.yml up -d
curl -fsS http://127.0.0.1:8088/healthz | jq .
```

Install the NGINX server block from `infra/nginx/`, replace the hostname and configure TLS. Then create the organisation webhook.

Run one workflow from each file in `examples/` and confirm that the temporary runner appears in the requested group and disappears after completion.
