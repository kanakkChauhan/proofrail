.PHONY: up down test lint migrate seed

up:
	docker compose up --build -d

down:
	docker compose down

test:
	cd backend && uv run pytest
	cd frontend && pnpm test

lint:
	cd backend && uv run ruff check . && uv run mypy app tests
	cd frontend && pnpm run lint && pnpm run typecheck

migrate:
	@echo "not yet implemented"

seed:
	@echo "not yet implemented"
