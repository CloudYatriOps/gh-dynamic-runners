.PHONY: validate build up down logs
COMPOSE = docker compose -f infra/docker/docker-compose.yml
validate:
	python3 -m compileall -q backend/controller/app backend/controller/tests
	$(COMPOSE) config >/dev/null
build:
	./infra/scripts/build-images.sh
up:
	$(COMPOSE) up -d
down:
	$(COMPOSE) down
logs:
	docker logs -f winfo-runner-controller
