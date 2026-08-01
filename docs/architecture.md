# Architecture

A LangGraph data-analyst agent over a Postgres warehouse. This document describes the code as it is in `src/durable_analyst/`, not the intended design. Decisions are in [docs/adr/](adr/); the file-by-file tour is in [codebase-guide.md](codebase-guide.md).

## 1. System context

```mermaid
flowchart LR
    U[Operator / client<br/>curl, scripts/demo.sh] -->|HTTP JSON| API[durable-analyst-agent<br/>FastAPI + LangGraph]
    API -->|Messages API, tools| LLM[Anthropic<br/>or llm-gateway via ANTHROPIC_BASE_URL]
    API -->|psycopg pool, owner role| PG[(Postgres<br/>checkpoints + runs + demo data)]
    API -->|asyncpg, read-only role| PG
    API -->|Docker SDK or e2b SDK| SB[Throwaway sandbox<br/>pandas, matplotlib, no network]
```

One service, one database, one model vendor, one sandbox backend selected at startup. There is no queue, no cache and no auth layer: every endpoint is open.

## 2. Container view

```mermaid
flowchart TB
    subgraph api[api container, python 3.12-slim]
        FA[FastAPI app<br/>api/app.py] --> RD[RunDriver<br/>graph/runner.py<br/>asyncio background tasks]
        RD --> G[CompiledStateGraph<br/>graph/build.py]
        G --> CP[AsyncPostgresSaver<br/>JsonPlusSerializer]
        G --> WH[AsyncpgWarehouse]
        G --> SBX[DockerSandbox or E2BSandbox]
        RD --> RR[PostgresRunRepository]
    end
    subgraph pg[postgres 16-alpine]
        S1[(schema checkpoints<br/>checkpoints, checkpoint_blobs,<br/>checkpoint_writes, checkpoint_migrations)]
        S2[(schema public<br/>runs, eval_runs, schema_migrations)]
        S3[(schema public<br/>customers, products, orders, order_items)]
    end
    CP -->|role analyst<br/>search_path=checkpoints,public| S1
    RR -->|role analyst, fully qualified public.*| S2
    WH -->|role analyst_ro<br/>READ ONLY txn, statement_timeout| S3
    SBX -->|/var/run/docker.sock, dev only| DD[Docker daemon]
    DD --> C1[sandbox container<br/>durable-analyst-sandbox:latest]
    SBX -.->|SANDBOX_BACKEND=e2b| E2B[e2b hosted sandbox]
    G -->|langchain-anthropic| AN[Anthropic API<br/>or llm-gateway]
```

Two database roles on one database:

| Role | Used by | Grants | Where it is set |
|---|---|---|---|
| `analyst` (owner) | `AsyncPostgresSaver`, `PostgresRunRepository`, `migrate` | full | `DATABASE_URL` |
| `analyst_ro` | `AsyncpgWarehouse` (model-written SQL, EXPLAIN, schema introspection) | `SELECT` on `public`, `default_transaction_read_only=on`, `statement_timeout=10s` | `DATA_DATABASE_URL`; role created in `scripts/seed_demo_db.sql` |

The checkpointer tables land in schema `checkpoints` because `adapters/db.py` opens every pool connection with `options=-c search_path=checkpoints,public`; `AsyncPostgresSaver.setup()` creates unqualified tables, so they go to the first schema on the path. Application tables are always written as `public.<table>`.

## 3. The graph

Defined in `graph/build.py`. Five nodes, three conditional routers.

```mermaid
flowchart TD
    START((START)) --> plan
    plan[plan<br/>one LLM call, step += 1] -->|no tool calls, or final_answer| finalize
    plan -->|step >= max_steps| budget_exceeded
    plan -->|one tool call| tools
    tools[tools<br/>describe_schema / run_sql / execute_code] -->|pending_approval set| approval
    tools -->|tool ran or errored| plan
    approval[approval<br/>interrupt]
    approval -->|approved| tools
    approval -->|rejected, status=cancelled| END1((END))
    finalize[finalize<br/>status=completed] --> END2((END))
    budget_exceeded[budget_exceeded<br/>status=failed] --> END3((END))
```

Router details, in evaluation order:

- `route_after_plan`: `finalize` if the AI message has no tool calls or any call is `final_answer`; else `budget_exceeded` if `should_stop(state, max_steps)` (`step >= max_steps`); else `tools`. A `final_answer` on the last allowed step still finalizes.
- `route_after_tools`: `approval` if `state.pending_approval` is not None, else `plan`.
- `route_after_approval`: `tools` if `approval_decision.approved`, else `END`.

Approval is reached from `tools`, not from `plan`: deciding whether `run_sql` needs a human requires `EXPLAIN (FORMAT JSON)` against the warehouse, which is I/O the router cannot do. The tools node runs the guard and the estimate, returns only `pending_approval` without executing, and after the decision the same tool call re-enters `tools` with `approval_decision` set. The planner is told to call exactly one tool per turn; extra calls in the same message get a `ToolMessage` saying they were ignored.

Tools exposed to the model (`services/planner.py`): `describe_schema`, `run_sql`, `execute_code`, `final_answer`. `final_answer` is never dispatched; `finalize` lifts the answer out of it and closes the tool call with a `ToolMessage("ok")` so the transcript stays valid for a later resume.

## 4. Sequences

### 4a. Run with a SQL approval interrupt, approve, completion

```mermaid
sequenceDiagram
    participant C as Client
    participant A as FastAPI routes
    participant D as RunDriver
    participant G as Graph
    participant W as AsyncpgWarehouse
    participant P as Postgres (checkpoints, runs)
    participant L as LLM

    C->>A: POST /runs {question}
    A->>D: start(question)
    D->>P: INSERT public.runs (running)
    D-->>A: thread_id
    A-->>C: 202 {thread_id, status: running}
    D->>G: ainvoke(initial_state) in asyncio task
    G->>L: plan (system prompt + messages)
    L-->>G: tool_call describe_schema
    G->>W: describe_schema()
    G->>P: checkpoint
    G->>L: plan
    L-->>G: tool_call run_sql(sql)
    G->>G: guard_select(sql)
    G->>W: estimate_rows: EXPLAIN (FORMAT JSON)
    W-->>G: widest Plan Rows >= threshold
    G->>G: tools returns pending_approval(kind=sql)
    G->>G: approval node: interrupt(request)
    G->>P: checkpoint with interrupt
    G-->>D: result with __interrupt__
    D->>P: UPDATE runs status=waiting_approval
    C->>A: GET /runs/{id}
    A->>D: summary()
    D->>G: aget_state
    A-->>C: 200 {status: waiting_approval, pending_approval}
    C->>A: POST /runs/{id}/approve {approved, edited_input?}
    A->>D: approve(decision)
    D->>G: aget_state (must have interrupts, else 409)
    D->>P: UPDATE runs status=running
    A-->>C: 202
    D->>G: ainvoke(Command(resume=decision)) in new task
    G->>G: approval re-runs, interrupt() returns decision
    G->>G: tools: run_sql with approval_decision (edited sql re-guarded)
    G->>W: run_select: READ ONLY txn, SET LOCAL statement_timeout, LIMIT max_rows+1
    G->>L: plan
    L-->>G: final_answer(answer)
    G->>G: finalize: status=completed
    G-->>D: result
    D->>P: UPDATE runs status=completed, answer, steps
```

### 4b. Crash and resume from checkpoint

```mermaid
sequenceDiagram
    participant C as Client
    participant A1 as API process 1
    participant P as Postgres (checkpoints, runs)
    participant A2 as API process 2

    C->>A1: POST /runs
    A1->>P: checkpoint after plan
    A1->>P: checkpoint after tools(describe_schema)
    A1->>P: checkpoint after plan (run_sql proposed)
    Note over A1: process killed (docker compose restart api)
    Note over A1,P: RunDriver.close cancels tasks.<br/>CancelledError is not Exception, so public.runs stays status=running
    A2->>P: lifespan: pool.open, SELECT to_regclass('public.runs')
    C->>A2: GET /runs/{id}
    A2->>P: aget_state: snapshot.next = ("tools",)
    A2-->>C: status running (repo row), tool_calls so far
    C->>A2: POST /runs/{id}/resume
    A2->>P: aget_state; snapshot.next non-empty, else 409
    A2->>P: UPDATE runs status=running
    A2-->>C: 202
    A2->>P: ainvoke(None): load last checkpoint
    Note over A2: only the pending node (tools) runs; earlier tool results come from the checkpoint
    A2->>P: checkpoints continue, run completes
```

Granularity: a checkpoint is written after each completed super-step. Work inside the interrupted node (an in-flight LLM call or SQL statement) is redone on resume; everything before it is not.

### 4c. execute_code through the Docker sandbox

```mermaid
sequenceDiagram
    participant T as tools node
    participant S as DockerSandbox (worker thread)
    participant D as Docker daemon
    participant K as sandbox container

    T->>T: needs_code_approval(env, always_approve_code)? then pending_approval instead
    T->>T: inputs["data.json"] = last_query_result {columns, rows}
    T->>S: run(code, inputs, timeout_s)
    S->>D: containers.create(image, sh -c ENTRYPOINT,<br/>network_disabled, read_only, tmpfs /workspace 64m + /tmp 32m,<br/>mem_limit, 1 CPU, pids 128, user 65534, cap_drop ALL, no-new-privileges)
    S->>D: start()
    D->>K: ENTRYPOINT polls /workspace/.ready every 0.1 s (100 tries, then exit 125)
    S->>D: put_archive(/workspace, tar[main.py, data.json, .ready])
    Note over K: tar extracts in order; .ready is last, so main.py is complete when seen
    K->>K: mkdir -p /workspace/out; exec python /workspace/main.py
    S->>D: wait(timeout=timeout_s)
    alt finished in time
        D-->>S: StatusCode
    else ReadTimeout
        S->>D: kill(); exit_code=137, timed_out=True
    end
    S->>D: logs(stdout), logs(stderr)
    S->>D: get_archive(/workspace/out) unless timed out
    S->>S: extract_artifacts: skip > 5 MB, strip the out/ prefix, base64
    S->>D: remove(force=True)
    S-->>T: SandboxResult{stdout, stderr, exit_code, artifacts, timed_out}
    T->>T: ToolMessage JSON {exit_code, timed_out, stdout, stderr, artifact names}
    T->>T: state.artifacts merged (merge_dicts), agent_sandbox_runs_total{outcome}
```

Files travel through `put_archive`/`get_archive` rather than bind mounts because the API itself may be a container talking to the host daemon. `/workspace` is a tmpfs, which exists only once the container is running, hence start first, then push the tar, with the `.ready` sentinel last. Docker errors (`DockerException`, `requests` errors) become `SandboxError`; the tools node catches every exception from a tool and returns it to the model as a tool error, so a sandbox outage does not fail the run by itself.

## 5. State model

`graph/state.py`, `AnalystState(TypedDict, total=False)`. Every field is checkpointed after every super-step.

| Field | Type | Reducer | Written by |
|---|---|---|---|
| `messages` | `list[AnyMessage]` | `add_messages` (append, dedupe by id) | plan (AIMessage), tools (one ToolMessage per call), finalize (closing ToolMessage) |
| `question` | `str` | replace | `initial_state` |
| `step` | `int` | replace | plan (`step + 1`) |
| `tool_calls` | `list[ToolCallRecord]` | `operator.add` (append-only) | tools, approval (`human_edit`, `human_reject`), finalize (`final_answer`) |
| `pending_approval` | `ApprovalRequest \| None` | replace | tools sets; approval and tools clear |
| `approval_decision` | `ApprovalDecision \| None` | replace | approval sets; tools clears after use |
| `last_query_result` | `QueryResult \| None` | replace | tools on `run_sql` |
| `artifacts` | `dict[str, str]` name to base64 | `merge_dicts` (later same name wins) | tools on `execute_code` |
| `answer` | `str \| None` | replace | finalize, budget_exceeded, approval (reject) |
| `status` | `RunStatus` | replace | finalize (`completed`), budget_exceeded (`failed`), approval (`cancelled`) |

`tool_calls` being append-only is what makes the trajectory eval work: the longest list across the state history is the whole path. Domain objects stored in state (`ToolCallRecord`, `ApprovalRequest`, `ApprovalDecision`, `QueryResult`, `RunStatus`) are registered in `graph/serde.py` through `JsonPlusSerializer(allowed_msgpack_modules=[...])`; without that registration the msgpack serde refuses them.

## 6. Data model

```mermaid
erDiagram
    runs {
        text thread_id PK
        text question
        text status
        text answer
        int steps
        timestamptz created_at
        timestamptz updated_at
    }
    eval_runs {
        bigserial id PK
        text thread_id
        text task_id
        boolean passed
        jsonb result
        timestamptz created_at
    }
    schema_migrations {
        text name PK
        timestamptz applied_at
    }
    checkpoints {
        text thread_id
        text checkpoint_ns
        text checkpoint_id
        text parent_checkpoint_id
        jsonb checkpoint
        jsonb metadata
    }
    checkpoint_blobs {
        text thread_id
        text channel
        text version
        bytea blob
    }
    checkpoint_writes {
        text thread_id
        text checkpoint_id
        text task_id
        int idx
        bytea blob
    }
    runs ||--o{ checkpoints : "thread_id, no FK"
    runs ||--o{ eval_runs : "thread_id, no FK"
    checkpoints ||--o{ checkpoint_blobs : "thread_id"
    checkpoints ||--o{ checkpoint_writes : "checkpoint_id"
```

- `public.runs`, `public.eval_runs`: `migrations/0001_init.sql`, applied by `adapters/migrate.py`, which records applied file names in `public.schema_migrations`.
- Schema `checkpoints`: created by the migration, populated by `AsyncPostgresSaver.setup()` (`checkpoints`, `checkpoint_blobs`, `checkpoint_writes`, `checkpoint_migrations`; the column list above is indicative, the library owns it).
- No foreign keys between `runs` and the checkpoint tables; `thread_id` is the join key by convention.
- `GET /runs/{id}` merges both: status comes from the checkpoint when it holds an interrupt, otherwise from `runs`; `steps` is the max of both; `tool_calls` and `pending_approval` come from the checkpoint only.

## 7. Cross-cutting

### Configuration

`core/config.py`: one `pydantic-settings` class read from `.env` and the environment, cached by `get_settings()`.

| Group | Keys |
|---|---|
| LLM | `ANTHROPIC_API_KEY` (required), `ANTHROPIC_BASE_URL`, `PLANNER_MODEL` |
| Postgres | `DATABASE_URL`, `DATA_DATABASE_URL`, `STATEMENT_TIMEOUT_MS` (>= 100), `MAX_ROWS` (1 to 10000) |
| Budget and approval | `MAX_STEPS` (1 to 50, default 12), `APPROVAL_ROW_THRESHOLD` (default 100000), `ALWAYS_APPROVE_CODE` |
| Sandbox | `SANDBOX_BACKEND` docker or e2b, `SANDBOX_IMAGE`, `SANDBOX_TIMEOUT_S` (1 to 600), `SANDBOX_MEMORY_MB` (>= 64), `E2B_API_KEY` |
| App | `HOST`, `PORT`, `LOG_LEVEL`, `ENV` dev, test or prod |

`core/container.py` is the only place settings become objects. It builds the pool, checkpointer, warehouse, sandbox, `GraphDeps` and the compiled graph, opening no connection until `start()`, which also refuses to serve if `public.runs` does not exist.

### Logging

`structlog`, JSON when `ENV != dev`, console otherwise. `api/app.py` wraps every request in `request_context()`, which binds `request_id` (the incoming `X-Request-ID` or a fresh 12-hex id) into contextvars and echoes it back in the `X-Request-ID` response header. Background graph tasks run outside a request, so their log lines carry no `request_id`; `RunDriver` logs `thread_id` instead.

### Errors to HTTP

`core/exceptions.py` defines the hierarchy; `api/errors.py` maps it once. Body shape: `{"error": message, "type": ClassName, "request_id": ...}`.

| Exception | HTTP | Raised from |
|---|---|---|
| `NotFoundError` | 404 | `RunDriver` when `runs` has no row, or the artifact name is unknown |
| `ApprovalRequiredError` | 409 | `approve` on a run without an interrupt; `resume` on a finished run (`snapshot.next` empty) |
| `SqlGuardError` | 400 | defined, never raised: the guard returns a verdict and the tools node feeds the rejection back to the model |
| `BudgetExceededError` | 422 | defined, never raised: the `budget_exceeded` node sets `status=failed` instead |
| `SandboxError` | 502 | raised by the sandbox adapters but caught inside the tools node, so it never reaches HTTP |
| `AppError` (base) | 500 | `Container.start` when migrations are missing, `build_sandbox` when e2b has no key (both at startup) |
| any other `Exception` | 500 `InternalError` | logged with traceback, message hidden |
| pydantic validation | 422 | FastAPI default body (`{"detail": [...]}`), not the shape above |

### Metrics

`core/metrics.py`, module-level Prometheus objects, scraped at `GET /metrics`.

| Name | Type | Labels | Incremented in |
|---|---|---|---|
| `agent_runs_total` | Counter | `status` | `finalize` (completed), `budget_exceeded` (failed), `RunDriver._drive` (cancelled; failed on exception) |
| `agent_steps_total` | Counter | none | `plan` node, once per LLM call |
| `agent_tool_latency_seconds` | Histogram | `tool` | tools node around `dispatch` |
| `agent_sandbox_runs_total` | Counter | `outcome` ok, error, timeout | tools node after `execute_code` |

### Background tasks in `RunDriver`

`graph/runner.py`. `start`, `approve` and `resume` each call `asyncio.create_task(self._drive(...))`, keep the task in a set and return immediately; the HTTP response is always 202 with `status=running`. `_drive` awaits `graph.ainvoke`, derives the status (`__interrupt__` present means `waiting_approval`, otherwise `state.status`) and writes it to `runs`. Exceptions mark the run `failed` with `answer="error: ..."`. `close()` cancels in-flight tasks on shutdown; their last checkpoint stays resumable.

### Code approval forced in production

`core/container.py` passes `always_approve_code=settings.always_approve_code or settings.env == "prod"` into `GraphDeps`, and `services/approval.py` `needs_code_approval(env, always)` returns true for `env == "prod"` as well. In `dev` and `test`, `execute_code` runs without a human unless `ALWAYS_APPROVE_CODE=true`. SQL approval is independent of env: a scan whose widest `EXPLAIN` node estimates `>= APPROVAL_ROW_THRESHOLD` rows always interrupts.

## 8. Deployment

### Local: `infra/docker/compose.yml`

| Service | Image | Role |
|---|---|---|
| `postgres` | `postgres:16-alpine` | `scripts/seed_demo_db.sql` runs once from `/docker-entrypoint-initdb.d/` on an empty `pgdata` volume: demo tables, deterministic data, `analyst_ro` role |
| `migrate` | API image | `python -m durable_analyst.adapters.migrate`, runs to completion before `api` |
| `sandbox-image` | `docker:27-cli` | mounts the host socket and builds `durable-analyst-sandbox:latest` on the host daemon, where the API's Docker SDK will look for it |
| `api` | `infra/docker/Dockerfile` | multi-stage `uv sync --frozen --no-dev --no-install-project`, runtime as uid 10001, `PYTHONPATH=/app/src`, stdlib health probe |

Docker socket caveat: `api` mounts `/var/run/docker.sock`. That is root-equivalent control of the host daemon and exists only so the API can spawn sibling sandbox containers locally. It is marked DEV ONLY in the compose file and in ADR-003. Do not ship it.

Note: the API image's `CMD` is `python -m durable_analyst`, but the package has no top-level `__main__.py`; the runnable module is `durable_analyst.api`.

### Hosted: e2b

Set `SANDBOX_BACKEND=e2b` and `E2B_API_KEY`, and install the `e2b` extra (`uv sync --extra e2b`). `adapters/sandbox_e2b.py` creates one hosted sandbox per execution, writes `main.py` and the inputs under `/workspace`, runs `python main.py` with the timeout, reads `/workspace/out` and kills the sandbox. This adapter has no integration test and has not been verified against the live e2b API; treat it as a sketch of the port contract.

### CI (`.github/workflows/ci.yml`)

`lint` (ruff, mypy strict), `unit` (pytest with coverage), `integration` (builds the sandbox image, testcontainers Postgres, real Docker), `eval-gate` (Postgres service, seed, migrate, sandbox image, `tests.evals.run --gate --auto-approve`, `--limit 10` on pull requests, sticky PR comment from `eval-results/summary.md`; skipped with a warning when `ANTHROPIC_API_KEY` is absent). A deploy job is sketched but commented out.

## 9. Decision log

| ADR | Decision | In code | Cost accepted |
|---|---|---|---|
| [001](adr/001-langgraph-with-postgres-checkpointer.md) | LangGraph `StateGraph` + Postgres checkpointer, runs addressed by `thread_id` | `graph/build.py`, `AsyncPostgresSaver` in `core/container.py`, `POST /runs/{id}/resume` | Framework dependency; graph kept small, logic in `services/` |
| [002](adr/002-interrupt-for-human-approval.md) | `interrupt()` in an approval node, resume with `Command(resume=decision)` | `graph/nodes/approval.py`, gating in `graph/nodes/tools.py`, `human_edit`/`human_reject` records | Clients must handle `waiting_approval`; approval reached from `tools` because the SQL gate needs EXPLAIN |
| [003](adr/003-sandboxed-code-execution.md) | One throwaway container per execution behind a `CodeSandbox` port; e2b as second adapter | `adapters/sandbox_docker.py`, `adapters/sandbox_e2b.py`, `infra/docker/sandbox/Dockerfile` | About 1 s cold start; Docker socket mount is dev-only |
| [004](adr/004-trajectory-evals.md) | Grade the path from checkpoint history, not only the answer | `tests/evals/trajectory.py` pure assertions, `tests/evals/run.py`, `tests/evals/gate.py` | Task set encodes one sensible path; assertions kept minimal |

## 10. Limits

- One tool call per planner turn. The tools node executes only the first call of an AI message and answers the rest with an "ignored" `ToolMessage`. Parallel tool use would need a different `tools` node and a change to how `pending_approval` is attached to a call.
- Repository status may lag the checkpoint. `runs.status` is written only when `ainvoke` returns. After a crash the row stays `running` while the checkpoint knows what is actually next; `GET /runs/{id}` corrects this only for interrupts (`snapshot.interrupts`), not for a run killed mid-step. Nothing scans for stuck runs; `resume` is the operator's job.
- Background tasks are per replica. `RunDriver` holds `asyncio.Task`s in process memory. Any replica can approve or resume (state is in Postgres), but a run in flight on a replica that dies is not picked up until someone calls `resume`. Two concurrent `resume` calls for the same thread are not prevented.
- No authentication or per-user isolation on the API.
- `MAX_ROWS` truncates query results before they reach the model and the sandbox; `execute_code` sees at most 500 rows by default, which is why the pandas eval tasks keep tolerances.
- The SQL guard lets `EXPLAIN` through textually and relies on the `analyst_ro` role plus the `READ ONLY` transaction as the second layer.
- Sandbox artifacts live inside the checkpoint (base64 in state). Large outputs inflate every later checkpoint; files above 5 MB are dropped by `extract_artifacts`.
