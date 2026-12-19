.PHONY: up down test test-db lint migrate seed

up:
	docker compose up --build -d

down:
	docker compose down

test:
	cd backend && uv run pytest tests/unit tests/property
	cd frontend && pnpm test

test-db:
	cd backend && uv run pytest tests/db

lint:
	cd backend && uv run ruff check . && uv run mypy app tests
	cd frontend && pnpm run lint && pnpm run typecheck

migrate:
	cd backend && uv run alembic upgrade head

seed:
	cd backend && PYTHONPATH=. uv run python ../scripts/seed_dev.py

eval-extraction:
	cd backend && PYTHONPATH=. uv run python ../scripts/eval_extraction.py --gateway rule_based
