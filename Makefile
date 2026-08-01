.PHONY: dev test test-integration eval eval-gate lint fmt sandbox-image migrate

dev:            ## postgres + api + sandbox image; seeds the demo schema
	docker compose -f infra/docker/compose.yml up --build

test:
	uv run pytest tests/unit

test-integration:
	uv run pytest tests/integration -m integration

eval:           ## run the trajectory task set, write eval-results/
	uv run python -m tests.evals.run --tasks tests/evals/tasks.jsonl

eval-gate:      ## fail on regression vs baseline
	uv run python -m tests.evals.run --tasks tests/evals/tasks.jsonl --gate tests/evals/baseline.json --max-drop 0.05

lint:
	uv run ruff check . && uv run ruff format --check . && uv run mypy

fmt:
	uv run ruff format . && uv run ruff check --fix .

sandbox-image:  ## build the throwaway execution image
	docker build -t durable-analyst-sandbox:latest infra/docker/sandbox

migrate:
	uv run python -m durable_analyst.adapters.migrate
