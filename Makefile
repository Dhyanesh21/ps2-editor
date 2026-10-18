.PHONY: up down logs test lint

up:
	docker compose up -d --build

down:
	docker compose down

logs:
	docker compose logs -f

test:
	docker compose exec -e REQUIRE_INTEGRATION=1 api pytest -rs

lint:
	ruff check app tests
	ruff format --check app tests
	mypy
