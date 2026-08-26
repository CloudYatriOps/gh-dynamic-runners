# Operations

- Health: `curl http://127.0.0.1:8088/healthz`
- Controller logs: `docker logs -f winfo-runner-controller`
- Active runners: `docker ps --filter label=winfo.dynamic-runner=true`
- Archived runner logs: `infra/docker/logs/`
- Prometheus: `http://127.0.0.1:9090/metrics`
- Rebuild images after tool or runner upgrades: `./infra/scripts/build-images.sh`
- Capacity is controlled globally and per group in `infra/docker/.env`. Jobs beyond configured capacity remain queued in GitHub.
