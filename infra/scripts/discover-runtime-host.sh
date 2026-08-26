#!/usr/bin/env bash
# Read-only inventory of winfodevops01, per docs/PREREQUISITES.md's two-machine
# model. Run this ON winfodevops01 (or `ssh winfodevops01 'bash -s' < this file`)
# and paste the output back. Nothing here modifies, prunes, or deletes anything.
set -uo pipefail
section() { printf '\n=== %s ===\n' "$1"; }

section "host"
hostname; uname -a; cat /etc/os-release 2>/dev/null | head -5

section "resources"
nproc; free -h; df -h /

section "docker"
docker version 2>&1
docker info 2>&1
docker compose version 2>&1

section "existing containers (all, including stopped)"
docker ps -a 2>&1

section "existing images"
docker images 2>&1

section "existing volumes"
docker volume ls 2>&1

section "existing networks"
docker network ls 2>&1

section "docker storage driver / root dir"
docker info --format '{{.DockerRootDir}} driver={{.Driver}}' 2>&1

section "listening ports"
(ss -tlnp 2>/dev/null || netstat -tlnp 2>/dev/null) | head -40

section "postgres"
which psql 2>&1
docker ps -a --filter ancestor=postgres 2>&1
systemctl status postgresql 2>&1 | head -5

section "credential directories present under /home/oci"
for d in .oci .aws .azure .kube .docker .config/argocd .gitconfig; do
  if [ -e "/home/oci/$d" ]; then echo "present: /home/oci/$d"; else echo "absent:  /home/oci/$d"; fi
done

section "existing deployment"
ls -la /opt/winfo-github-dynamic-runners 2>&1

section "connectivity"
curl -fsS -o /dev/null -w 'github.com: %{http_code}\n' https://api.github.com 2>&1
curl -fsS -o /dev/null -w 'ghcr.io: %{http_code}\n' https://ghcr.io/v2/ 2>&1
