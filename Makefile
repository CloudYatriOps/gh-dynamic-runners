.PHONY: validate test lint up down logs
COMPOSE = docker compose -f infra/docker/docker-compose.yml
PY = python3
export PYTHONPATH = backend/controller

# Local targets. These need no Docker daemon - Docker lives on the runtime host.
validate: lint test
	$(PY) -m compileall -q backend/controller/app backend/controller/tests
lint:
	$(PY) -m ruff check backend/controller/app backend/controller/tests
test:
	$(PY) -m pytest -q backend/controller/tests
	bash infra/scripts/test-render-env.sh

# Runtime-host targets. Runner images are built by
# .github/workflows/build-runner-images.yml and pulled from GHCR, so there is
# no local image build.
up:
	$(COMPOSE) up -d
down:
	$(COMPOSE) down
logs:
	docker logs -f gh-dynamic-runners-controller
