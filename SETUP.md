# Setup & Run Guide: durable-analyst-agent

A LangGraph data-analyst agent with durable Postgres checkpointing, human-in-the-loop approvals via graph interrupts, sandboxed Python execution (Docker or e2b), and trajectory-based evals that assert tool order, step budgets, and approval compliance — not just the final answer. FastAPI serves `/runs` (create/status/resume/approve/crash-resume).

## Prerequisites

| Tool | Version | Why | Install hint |
|------|---------|-----|--------------|
| Python | ≥3.11 (project uses 3.12) | `requires-python` | `uv python install 3.12` |
| uv | ≥0.5 | Package manager, runs scripts | `pipx install uv` |
| Docker Desktop + compose | ≥2.20 | Postgres, API, sandbox containers | Docker Desktop installer |
| make | any | Makefile targets | Git for Windows includes it |
| git | ≥2.40 | Version control | Git for Windows |
| jq, curl | any | Demo scripts (`scripts/demo.sh`, `scripts/crash_demo.sh`) | `choco install jq curl` or Git Bash |

No GPU needed. Models (Sonnet 5.5, Haiku 5.5) called via Anthropic API (or routed through llm-gateway).

## Accounts & credentials

| Env var | Where to get it | Plan / scopes | What breaks without it | Approx. cost |
|---------|-----------------|---------------|------------------------|--------------|
| `ANTHROPIC_API_KEY` | https://console.anthropic.com | API key with Messages access | Planner LLM, tool calls, evals | Pay-per-token |
| `ANTHROPIC_BASE_URL` (optional) | Your llm-gateway deployment | Gateway API key with `gw_` prefix | Routes LLM calls through gateway for rate limits, caching, cost metering | Free if local gateway |
| `E2B_API_KEY` (optional) | https://e2b.dev | API key for e2b code interpreter | Switches sandbox backend from Docker to e2b | e2b pricing |
| GitHub secrets (CI) | Repo → Settings → Secrets | `ANTHROPIC_API_KEY` | CI eval gate | Free on GitHub Actions |

`ANTHROPIC_API_KEY` is **required**. Everything else optional with local defaults.

## Environment variables

From `.env.example` and `src/durable_analyst/core/config.py`:

| Variable | Default | Required? | Meaning |
|----------|---------|-----------|---------|
| `ANTHROPIC_API_KEY` | — | **yes** | Anthropic API key |
| `ANTHROPIC_BASE_URL` | (empty) | no | Route through llm-gateway (e.g. `http://localhost:8080`) |
| `PLANNER_MODEL` | `claude-sonnet-5-5` | no | LLM for planning & tool calling |
| `DATABASE_URL` | `postgresql://analyst:analyst@localhost:5432/analyst` | no | Checkpoints + run metadata (owner role) |
| `DATA_DATABASE_URL` | `postgresql://analyst_ro:analyst_ro@localhost:5432/analyst` | no | Read-only data warehouse connection |
| `STATEMENT_TIMEOUT_MS` | `10000` | no | Per-transaction statement timeout |
| `MAX_ROWS` | `500` | no | Hard cap on rows returned to the model |
| `MAX_STEPS` | `12` | no | Planner step budget per run |
| `APPROVAL_ROW_THRESHOLD` | `100000` (dev override: `1000`) | no | EXPLAIN row estimate above this → interrupt for approval |
| `ALWAYS_APPROVE_CODE` | `false` (dev override: `true`) | no | In `prod`, forces code execution to require approval |
| `SANDBOX_BACKEND` | `docker` | no | `docker` \| `e2b` |
| `SANDBOX_IMAGE` | `durable-analyst-sandbox:latest` | no | Docker image name for sandbox |
| `SANDBOX_TIMEOUT_S` | `30` | no | Container timeout |
| `SANDBOX_MEMORY_MB` | `512` | no | Container memory limit |
| `E2B_API_KEY` | (empty) | no | e2b API key if `SANDBOX_BACKEND=e2b` |
| `HOST` | `0.0.0.0` | no | API bind address |
| `PORT` | `8000` | no | API port |
| `LOG_LEVEL` | `INFO` | no | Structlog level |
| `ENV` | `dev` | no | `dev` \| `test` \| `prod` (forces `ALWAYS_APPROVE_CODE=true`) |

> `.env.example` is committed; `.env` is **never** committed. Copy and fill in `ANTHROPIC_API_KEY`.

## Local development (step by step)

```bash
# 1. Clone & enter
git clone <your-fork> durable-analyst-agent && cd durable-analyst-agent

# 2. Environment
cp .env.example .env
# Edit .env and add ANTHROPIC_API_KEY

# 3. Install Python deps (dev extra for tests)
uv sync --extra dev

# 4. Build sandbox image (one-time, or `make sandbox-image`)
docker build -t durable-analyst-sandbox:latest infra/docker/sandbox

# 5. Start stack (Postgres seeded with demo schema, migrations, API)
make dev
# or: docker compose -f infra/docker/compose.yml up --build
# Wait for healthcheck: curl -sf localhost:8000/healthz

# 6. Run tests
make test           # unit tests (55 tests)
make test-integration  # needs Docker (testcontainers)

# 7. Smoke test via demo script (asks a question requiring a plot → approval gate)
bash scripts/demo.sh
# Output: run created → waiting_approval → proposal shown → approve → answer + tool history
```

### API endpoints

| Endpoint | Method | Purpose |
|----------|--------|---------|
| `/healthz` | GET | Liveness probe (200 = ok) |
| `/runs` | POST | Create a run: `{"question": "..."}` → returns `{"id": "<thread_id>"}` |
| `/runs/{id}` | GET | Run status + history + answer (if completed) |
| `/runs/{id}/approve` | POST | Approve/reject/edit: `{"approved": true, "edited_input": {...}, "reason": "..."}` |
| `/runs/{id}/resume` | POST | Resume from last checkpoint after crash/restart |

### Demo & durability scripts

```bash
bash scripts/demo.sh "Average order value per country for all orders, and plot it"
# Hits approval gate (code execution requires approval in dev with low threshold)

bash scripts/crash_demo.sh "Top 5 product categories by revenue in 2024, excluding cancelled orders"
# Starts run, waits 4s, restarts API container, resumes from checkpoint, completes
```

## Running tests and evals

| Command | What it runs | Needs |
|---------|--------------|-------|
| `make test` | `pytest tests/unit` (55 tests) | Python deps only |
| `make test-integration` | `pytest tests/integration -m integration` | Docker (testcontainers Postgres) |
| `make eval` | 25 trajectory tasks → `eval-results/<ts>.json` + `summary.md` | Running stack + `ANTHROPIC_API_KEY` |
| `make eval-gate` | Same + fails if task success drops >5% vs `tests/evals/baseline.json` | Same + baseline file |

### Eval details

- `tests/evals/tasks.jsonl` — 25 tasks with `id`, `question`, `assertions[]` (`precedes`, `never_calls`, `max_steps`, `requires_approval`), `expected_answer` (`type`: `number`/`set`/`text`), optional `oracle_sql` to derive ground truth from seeded DB.
- `tests/evals/baseline.json` — committed `task_success_rate` baseline.
- `tests/evals/run.py` — drives real graph against real DB + model, auto-approves interrupts, grades with `tests/evals/trajectory.py` (pure functions: `precedes`, `never_calls`, `max_steps`, `requires_approval`, `answer_matches`).
- `tests/evals/gate.py` — compares `task_success_rate` to baseline, allows `max_drop` (default 0.05).
- CI gate in `.github/workflows/ci.yml` runs `make eval-gate`.

**Cost estimate**: 25 tasks × ~3–6 LLM calls (plan, tools, approval reasoning, finalize) ≈ 75–150 calls. ~$0.05–0.20 per run.

### Refreshing the baseline

```bash
make eval
# Inspect eval-results/summary.md → copy task_success_rate to tests/evals/baseline.json
git add tests/evals/baseline.json
git commit -m "chore(eval): update trajectory baseline to X.XX"
```

## Running in Docker (full stack)

```bash
docker compose -f infra/docker/compose.yml up --build

# Services:
# postgres:   5432 (seeded with demo schema + analyst_ro role via init SQL)
# migrate:    runs once, exits
# sandbox-image: builds durable-analyst-sandbox:latest on host daemon (via socket)
# api:        8000 (mounts host docker.sock to spawn sibling sandbox containers)

# Volumes: pgdata (persists checkpoints + demo data)
```

> **Security note**: The compose mounts `/var/run/docker.sock` into the API container so it can spawn sibling sandbox containers. This is **dev only** (ADR-003). Production uses `SANDBOX_BACKEND=e2b` — no Docker socket needed.

### Rebuild API only

```bash
docker compose -f infra/docker/compose.yml build api
docker compose -f infra/docker/compose.yml up -d api
```

## Deployment

### Production considerations (not fully implemented in this repo)

| Area | Dev (compose) | Production needs |
|------|---------------|------------------|
| Sandbox | Docker socket mount → sibling containers | `SANDBOX_BACKEND=e2b` (set `E2B_API_KEY`) or dedicated DinD task |
| Auth | None | API key / OAuth on `/runs` endpoints |
| Checkpoints | Single Postgres | Read replica for checkpointer, connection pooling |
| Data warehouse | Same Postgres, read-only role | Separate read-replica, row-level security |
| Observability | None built-in | Prometheus metrics (add `prometheus-client` endpoints), OpenTelemetry |
| Scaling | Single API replica | Stateless API → horizontal scaling; checkpointer is Postgres so multi-replica works |
| Secrets | `.env` file | Vault / AWS Secrets Manager / SSM Parameter Store |

### Dockerfile notes

- Multi-stage: `builder` (uv sync frozen, no-dev) → `runtime` (python:3.12-slim, non-root uid 10001)
- `PYTHONPATH=/app/src` so `src/` doesn't need installing
- Healthcheck uses stdlib `urllib` (no curl in slim)

## CI/CD

Workflows in `.github/workflows/`:
- `ci.yml` — on push/PR: lint → typecheck → unit tests → integration tests (testcontainers) → **eval gate** (needs `ANTHROPIC_API_KEY` secret) → build Docker image

**Required GitHub repository secrets**:
| Secret | Used by |
|--------|---------|
| `ANTHROPIC_API_KEY` | eval gate |

The **eval gate** step runs `make eval-gate` and fails the PR if task success drops >5% below `tests/evals/baseline.json`.

## Troubleshooting

| Problem | Cause | Fix |
|---------|-------|-----|
| `docker: permission denied` in `scripts/demo.sh` | User not in docker group | `newgrp docker` or log out/in; on Windows ensure Docker Desktop integration is on |
| `sandbox-image` service fails: "Cannot connect to the Docker daemon" | Host Docker socket not accessible | On Windows: Docker Desktop → Settings → Resources → Advanced → enable "Expose daemon on tcp://localhost:2375" OR use Git Bash with Docker Desktop WSL2 backend |
| `make dev` hangs on `sandbox-image` | Previous build container stuck | `docker compose -f infra/docker/compose.yml down -v && docker system prune -f` |
| `psycopg` connection refused / `pg_isready` fails | Postgres not ready | Compose healthcheck handles this; if manual: `docker compose up -d postgres && sleep 10` |
| `ALWAYS_APPROVE_CODE=true` but approval still requested | `ENV=prod` forces it false | Check `.env` has `ENV=dev`; in prod, code execution always requires approval |
| Approval threshold never triggers | `APPROVAL_ROW_THRESHOLD` too high (default 100k) | Dev `.env.example` sets `1000` for demo; verify your `.env` |
| `execute_code` tool fails: "container exited with code 137" | OOM (memory limit hit) | Increase `SANDBOX_MEMORY_MB` or simplify the pandas task |
| `e2b` backend: "API key invalid" | `E2B_API_KEY` missing or wrong | Get key from e2b.dev dashboard; set in `.env` |
| Crash resume returns "run not found" | Checkpoint schema missing or wrong DB | Run `make migrate` or `uv run python -m durable_analyst.adapters.migrate` |
| Unit tests fail: `ModuleNotFoundError: No module named 'tests'` | `pytest.ini` pythonpath missing | Ensure `pythonpath = ["."]` in `pyproject.toml` `[tool.pytest.ini_options]` |
| Port 8000 / 5432 already in use | Another service | `docker compose down` other stacks; or change compose port mappings |

## Make targets reference

| Target | Description |
|--------|-------------|
| `dev` | `docker compose -f infra/docker/compose.yml up --build` (postgres, migrate, sandbox-image, api) |
| `test` | Unit tests (`uv run pytest tests/unit`) |
| `test-integration` | Integration tests (`uv run pytest tests/integration -m integration`) |
| `eval` | Run trajectory tasks, write `eval-results/<ts>.json` + `summary.md` |
| `eval-gate` | Run eval and fail if task success drops >5% vs baseline |
| `lint` | `ruff check . && ruff format --check . && mypy` |
| `fmt` | `ruff format . && ruff check --fix .` |
| `sandbox-image` | `docker build -t durable-analyst-sandbox:latest infra/docker/sandbox` |
| `migrate` | `uv run python -m durable_analyst.adapters.migrate` |

---

Full setup, credentials and troubleshooting: [SETUP.md](SETUP.md)