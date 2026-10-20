.PHONY: up down logs test lint openapi

up:
	[ -f .env ] || cp .env.example .env
	docker compose up -d --build

down:
	docker compose down

logs:
	docker compose logs -f

test:
	# The provider keys are blanked, so no test can reach a paid API even if .env has real ones.
	docker compose exec -e REQUIRE_INTEGRATION=1 -e DEEPGRAM_API_KEY= -e GROQ_API_KEY= -e LLM_API_KEY= api pytest -rs

lint:
	ruff check app tests scripts runner
	ruff format --check app tests scripts runner
	mypy

openapi:
	python3 scripts/export_openapi.py
