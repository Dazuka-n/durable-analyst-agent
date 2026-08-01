# durable-analyst-agent — a LangGraph data analyst that survives restarts, waits for human approval, runs code in a throwaway container, and is graded on its trajectory

An agent that answers questions over a Postgres warehouse by inspecting the
schema, writing read-only SQL, and running pandas code when a number needs
computing or a chart needs drawing. Every super-step is checkpointed to Postgres,
so a crash mid-run is resumed from the last checkpoint rather than restarted.
Expensive queries and all code execution pause the graph with an `interrupt`
until a human approves, edits or rejects the proposal, from any replica, at any
time. Model-written code runs in a network-less, read-only, resource-capped
container that is deleted afterwards. The eval does not only check the answer:
it reads the checkpoint history and asserts the path (schema before query, query
before code, step budget, approval compliance).

## Results

Trajectory eval (`make eval`), 25 tasks over the demo e-commerce schema. Written
to `eval-results/`; the table below is the latest committed run.

| Metric | Value |
|---|---:|
| Task success (answer matches) | _pending first run_ |
| Assertion pass rate (tool order, forbidden tools, budget) | |
| Approval compliance (asked when required) | |
| Mean steps per task | |
| Budget violations | |
| p95 run time | |

CI fails a pull request if task success drops more than 5 points below
`tests/evals/baseline.json`.

## Architecture

```mermaid
flowchart LR
    C[Client] -->|POST /runs| API[FastAPI]
    API --> G[LangGraph StateGraph]
    subgraph G[LangGraph StateGraph]
        direction LR
        P[plan<br/>LLM with tools] --> T[tools<br/>describe_schema · run_sql · execute_code]
        T --> A[approval<br/>interrupt]
        A --> T
        T --> P
        P --> F[finalize]
    end
    G -.checkpoints.-> PG[(Postgres<br/>checkpoints · runs · demo data)]
    T -->|READ ONLY txn, read-only role| PG
    T --> S[CodeSandbox<br/>docker: no network, read-only fs, mem/cpu/pids caps]
    API -->|GET /runs/id · POST approve · POST resume| G
```

- **Durable by checkpoint, addressed by `thread_id`.** Resume after a crash is one API call ([ADR-001](docs/adr/001-langgraph-with-postgres-checkpointer.md)).
- **Approval is a graph interrupt**, not a polling loop: waiting costs nothing and "edit and continue" comes for free ([ADR-002](docs/adr/002-interrupt-for-human-approval.md)).
- **Untrusted code runs in a throwaway container** behind a `CodeSandbox` port, with an e2b adapter as the hosted alternative ([ADR-003](docs/adr/003-sandboxed-code-execution.md)).
- **Trajectory assertions are pure functions over checkpoint history**; the LLM only produces the path ([ADR-004](docs/adr/004-trajectory-evals.md)).

Full design: [docs/architecture.md](docs/architecture.md).

## Demo

```bash
make dev                      # postgres (seeded), migrate, api
make sandbox-image            # one-off: the execution image
bash scripts/demo.sh          # run → waiting_approval → approve → answer + history
bash scripts/crash_demo.sh    # restart the api mid-run, resume, same answer
```

## Quickstart

```bash
git clone <repo> && cd durable-analyst-agent
cp .env.example .env          # ANTHROPIC_API_KEY (or ANTHROPIC_BASE_URL=http://localhost:8080 via llm-gateway)
make dev && make sandbox-image
make test
```

Full setup, credentials and troubleshooting: [SETUP.md](SETUP.md)

## Key design decisions

1. LangGraph with a Postgres checkpointer over a hand-rolled loop or a workflow engine ([ADR-001](docs/adr/001-langgraph-with-postgres-checkpointer.md)).
2. `interrupt()` for human approval ([ADR-002](docs/adr/002-interrupt-for-human-approval.md)).
3. Throwaway containers for model-written code, e2b as a swap-in ([ADR-003](docs/adr/003-sandboxed-code-execution.md)).
4. Trajectory evals, not answer-only evals ([ADR-004](docs/adr/004-trajectory-evals.md)).

## What failed / what I'd do differently

- **Answer-only grading passed a run that scanned the whole orders table four times.** Trajectory assertions (step budget, approval required above a row estimate) made that a failure, which is what it should be.
- **`exec()` with a restricted namespace was escapable in minutes** and one infinite loop took the API down. Moved to containers with hard limits; cold start is the cost.
- **Approval through a polling flag held a worker per waiting run.** `interrupt()` plus a checkpoint row replaced it.
- **The Docker socket mount is a dev convenience, not a deployment story.** Production uses the e2b adapter; the ADR says so plainly.

## Project docs

[architecture.md](docs/architecture.md) · [codebase-guide.md](docs/codebase-guide.md) · [evals.md](docs/evals.md) · [ADRs](docs/adr/) · [CONTRIBUTING.md](CONTRIBUTING.md)
