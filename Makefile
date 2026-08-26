.PHONY: validate build up down logs
validate:
	python3 -m compileall -q controller/app controller/tests
	docker compose config >/dev/null
build:
	./scripts/build-images.sh
up:
	docker compose up -d
down:
	docker compose down
logs:
	docker logs -f winfo-runner-controller
