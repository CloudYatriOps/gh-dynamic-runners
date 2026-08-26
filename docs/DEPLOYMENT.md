# Deployment

```bash
sudo mkdir -p /opt/winfo-github-dynamic-runners
sudo chown -R oci:oci /opt/winfo-github-dynamic-runners
cd /opt/winfo-github-dynamic-runners
cp .env.example .env
chmod 600 .env
mkdir -p secrets logs
chmod 700 secrets
# copy GitHub App PEM to secrets/github-app.pem
chmod 600 secrets/github-app.pem
./scripts/preflight.sh
./scripts/build-images.sh
docker compose up -d
curl -fsS http://127.0.0.1:8088/healthz | jq .
```

Install the NGINX server block, replace the hostname and configure TLS. Then create the organisation webhook.

Run one workflow from each file in `examples/` and confirm that the temporary runner appears in the requested group and disappears after completion.
