# Codebase guide

How to read `src/durable_analyst/` and `tests/evals/`. For the design see [architecture.md](architecture.md); for the HTTP surface see [api.md](api.md).

## Reading order

1. `domain/models.py` and `domain/ports.py`: the nouns and the capabilities everything else is written against.
2. `graph/state.py`, then `graph/build.py`: what is checkpointed and how the five nodes connect.
3. `graph/nodes/plan.py`, `tools.py`, `approval.py`, `finalize.py`: the node bodies, in the order a run visits them.
4. `services/planner.py`, `sql_guard.py`, `approval.py`, `budget.py`: the pure logic the nodes call.
5. `graph/runner.py` and `api/routes.py`: how HTTP turns into background graph invocations.
6. `core/container.py`: how real adapters are wired. Then the adapters themselves.
7. `tests/fakes.py` and `tests/unit/test_graph_routing.py`: the fastest way to see the graph run end to end without a model or a database.
8. `tests/evals/trajectory.py` and `run.py`: how a run is graded.

## Dependency rule

```
api  ->  graph  ->  services  ->  domain
 |         |            ^
 v         v            |
core/container -> adapters -----
```

- `domain/` imports nothing from the package. Models are frozen pydantic; ports are `typing.Protocol`.
- `services/` imports only `domain` (and the stdlib, pydantic, sqlglot). No I/O, no logging, no metrics.
- `graph/` imports `domain`, `services`, `core.logging`, `core.metrics`, and LangGraph. Nodes talk to the outside world only through `GraphDeps` ports.
- `adapters/` implement ports; they import `domain`, `core.exceptions`, `core.logging`, and one exception: `adapters/warehouse.py` imports `services.approval.plan_rows_scanned`.
- `api/` imports `graph.runner`, `core`, `domain` models for schemas. Nothing imports from `api`.
- `core/container.py` is the composition root and the only module allowed to import everything.
- `tests/evals/` imports the package like a client would and additionally the real `Container`.

## Module map

| File | Role |
|---|---|
| `core/config.py` | `Settings` (pydantic-settings), `get_settings()` singleton |
| `core/container.py` | `Container` dataclass, `build_container`, `build_sandbox`; opens connections in `start()` |
| `core/exceptions.py` | `AppError` hierarchy with `status_code` |
| `core/logging.py` | structlog setup, `request_context()` contextvar binding |
| `core/metrics.py` | four Prometheus metrics |
| `domain/models.py` | `RunStatus`, `ToolCallRecord`, `ApprovalRequest`, `ApprovalDecision`, `RunSummary`, `SandboxResult`, `QueryResult`, schema types |
| `domain/ports.py` | `DataWarehouse`, `CodeSandbox`, `RunRecord`, `RunRepository` protocols |
| `graph/state.py` | `AnalystState`, reducers, `initial_state()` |
| `graph/build.py` | node names, three routers, `build_graph()` |
| `graph/deps.py` | `GraphDeps` frozen dataclass: ports plus per-run settings |
| `graph/runner.py` | `RunDriver`: background tasks, approve, resume, summary, history, artifact |
| `graph/serde.py` | `JsonPlusSerializer` with the domain models registered |
| `graph/nodes/plan.py` | one LLM call per step with tools bound |
| `graph/nodes/tools.py` | dispatch, approval gating, trajectory record, one tool per turn |
| `graph/nodes/approval.py` | `interrupt()`, `human_edit`/`human_reject` records |
| `graph/nodes/finalize.py` | `finalize`, `make_budget_exceeded_node` |
| `services/planner.py` | tool names, Anthropic tool schemas, `build_system_prompt()` |
| `services/sql_guard.py` | `guard_select()`: single read-only statement via sqlglot |
| `services/approval.py` | `needs_sql_approval`, `needs_code_approval`, `plan_rows_scanned` |
| `services/budget.py` | `StepBudget`, `should_stop` |
| `adapters/db.py` | psycopg `AsyncConnectionPool` factory with `search_path=checkpoints,public` |
| `adapters/migrate.py` | apply `migrations/*.sql`, then `AsyncPostgresSaver.setup()` |
| `adapters/runs.py` | `PostgresRunRepository`, `RunRow` |
| `adapters/warehouse.py` | `AsyncpgWarehouse`: schema text, EXPLAIN estimate, guarded SELECT |
| `adapters/sandbox_docker.py` | `DockerSandbox`: throwaway container per run |
| `adapters/sandbox_e2b.py` | `E2BSandbox`: hosted alternative, unverified |
| `adapters/llm.py` | `ChatAnthropic` factory with optional `base_url` |
| `api/app.py` | app factory, lifespan, `X-Request-ID` middleware |
| `api/routes.py` | eight endpoints |
| `api/schemas.py` | request/response bodies, `RunDetail.from_summary` |
| `api/errors.py` | `AppError` to JSON, catch-all 500 |
| `api/__main__.py` | uvicorn entrypoint |
| `tests/fakes.py` | `ScriptedLLM`, `FakeWarehouse`, `FakeSandbox`, `MemoryRunRepository` |
| `tests/evals/trajectory.py` | pure assertions and `evaluate()` |
| `tests/evals/run.py` | eval CLI: oracle fill, per-task threshold, auto-approve, summary, gate |
| `tests/evals/gate.py` | `gate(summary, baseline, max_drop)` |
| `tests/evals/tasks.jsonl` | 25 tasks |
| `tests/evals/baseline.json` | gate baseline (placeholder 0.8) |

## Deep dives

### core/config.py
**Purpose** Every knob the service reads, validated once.
**Why it exists separately** One `Settings` class is the CONTRIBUTING rule; nothing else reads `os.environ`.
**Inputs-outputs** `.env` and environment in; a frozen-by-convention `Settings` out of `get_settings()` (`lru_cache`).
**Collaborators** `core/container.py`, `api/app.py`, `adapters/migrate.py`, `tests/evals/run.py`.
**Extension points** Add a field with a `Field(ge=..., le=...)` bound, then `.env.example` and `compose.yml` (PR checklist).
**Gotchas** `anthropic_api_key` is required even where no model is called (integration CI sets `ci-dummy`). `always_approve_code` is only the operator flag; prod forcing happens in `container.py`.

### core/container.py
**Purpose** Build adapters from settings, wire `GraphDeps`, compile the graph.
**Why it exists separately** Composition root; the one place allowed to import adapters, graph and services together.
**Inputs-outputs** `Settings` in; `Container` with pool, checkpointer, repo, warehouse, sandbox, deps, graph out. No I/O until `start()`.
**Collaborators** `make_pool`, `AsyncPostgresSaver(pool, serde=make_serde())`, `build_graph`.
**Extension points** `build_sandbox` is the switch for new sandbox backends; swap `AsyncpgWarehouse` for another `DataWarehouse` here.
**Gotchas** `start()` checks `to_regclass('public.runs')` and raises `AppError` if migrations have not run, so the API fails fast. `always_approve_code or env == "prod"` is applied here. `close()` closes the warehouse only if it is the asyncpg implementation.

### core/exceptions.py and api/errors.py
**Purpose** One exception hierarchy, mapped to HTTP once.
**Why it exists separately** Services and adapters raise domain-shaped errors without knowing HTTP.
**Inputs-outputs** `AppError(message)` with class-level `status_code`; JSON `{error, type, request_id}`.
**Collaborators** `RunDriver` raises `NotFoundError` and `ApprovalRequiredError`; sandbox adapters raise `SandboxError`.
**Extension points** Subclass `AppError`, set `status_code`; the handler needs no change.
**Gotchas** `SqlGuardError` and `BudgetExceededError` are never raised: the guard returns a `GuardVerdict` and the budget is a node. `SandboxError` is swallowed by the tools node's `except Exception`, so 502 never surfaces. The catch-all handler asserts `isinstance(exc, AppError)` only in the typed handler; unknown errors go to `unhandled_error_handler`.

### core/logging.py
**Purpose** structlog JSON logging with a `request_id` bound through contextvars.
**Why it exists separately** The middleware, the CLI and the eval runner all configure logging the same way.
**Inputs-outputs** `configure_logging(level, json_output)`; `request_context(rid)` yields the id and unbinds on exit.
**Collaborators** `api/app.py` middleware, `api/errors.py` reads the contextvar for the error body.
**Extension points** Add processors to the list; add more contextvars in `request_context`.
**Gotchas** `configure_logging` is called in the lifespan, so logs emitted at import time use structlog defaults. Background tasks spawned by `RunDriver` have no `request_id` in their context.

### domain/models.py
**Purpose** Frozen pydantic models shared by graph state, API responses and the eval.
**Why it exists separately** No I/O, importable from anywhere, serialisable into checkpoints.
**Inputs-outputs** Pure data. `RunStatus` is a `StrEnum` so `str(status)` is the value.
**Collaborators** `graph/serde.py` registers five of them for msgpack; `api/schemas.py` embeds `ApprovalRequest` and `ToolCallRecord` directly.
**Extension points** New state payloads go here and must be added to `make_serde()`.
**Gotchas** `ToolCallRecord.result_preview` is truncated to 4000 chars by the tools node and to 200 in `RunDetail.history`. `SandboxResult.artifacts` is base64 text, not bytes.

### domain/ports.py
**Purpose** Capability protocols: `DataWarehouse`, `CodeSandbox`, `RunRepository`, `RunRecord`.
**Why it exists separately** Services and nodes depend on these; tests substitute `tests/fakes.py` without mocks.
**Inputs-outputs** Async methods returning domain models.
**Collaborators** Implemented by `adapters/warehouse.py`, `sandbox_docker.py`, `sandbox_e2b.py`, `runs.py`.
**Extension points** A new backend only has to satisfy the protocol; no registration.
**Gotchas** `RunRepository.list_recent` has no caller and no endpoint. `CodeSandbox.run(code, inputs, timeout_s)` takes `timeout_s=0` to mean "use the adapter default" in both adapters.

### graph/state.py
**Purpose** `AnalystState` and its reducers; `initial_state()`.
**Why it exists separately** The checkpoint schema in one file; nodes return partial updates against it.
**Inputs-outputs** TypedDict with `total=False`; reducers `add_messages`, `operator.add`, `merge_dicts`.
**Collaborators** Every node, `runner.summary`, `trajectory.extract_tool_calls`.
**Extension points** New field: add here, choose a reducer, and register any new model type in `serde.py`.
**Gotchas** `tool_calls` is append-only; returning `[]` is the way to "not add". `pending_approval` and `approval_decision` must be cleared explicitly (`None`) because they use replace semantics. `messages` dedupes by id, which is why `ScriptedLLM` copies messages with `id=None`.

### graph/build.py
**Purpose** Node registration and the three routers.
**Why it exists separately** Keeps LangGraph wiring away from node bodies so the ADR-001 migration cost stays in one file.
**Inputs-outputs** `GraphDeps` and a `BaseCheckpointSaver | None`; a `CompiledStateGraph`.
**Collaborators** `last_tool_calls` (tools), `should_stop` (budget), `FINAL_ANSWER` (planner).
**Extension points** New node: add a constant, `add_node`, and extend a router; keep routers pure.
**Gotchas** `route_after_plan` checks `final_answer` before the budget, so an answer on the last step completes rather than fails. `approval -> END` on rejection relies on the approval node setting `status=cancelled`. Compiling with `checkpointer=None` disables `interrupt()` resumption; unit tests use `MemorySaver(serde=make_serde())`.

### graph/runner.py
**Purpose** `RunDriver`: start, approve, resume, summary, history, artifact, close.
**Why it exists separately** The API must never await a graph; this is the only place `asyncio.create_task` is called.
**Inputs-outputs** `thread_id` in; `RunSummary`, checkpoint list, base64 artifact out. `status_from_result` reads `__interrupt__`.
**Collaborators** `CompiledStateGraph.ainvoke/aget_state/aget_state_history`, `RunRepository`.
**Extension points** A `cancel` endpoint would live here (there is none). Replace the in-memory task set with a queue for multi-replica pickup.
**Gotchas** `approve` requires `snapshot.interrupts`; `resume` requires `snapshot.next`, so resuming a waiting run re-enters the approval node and re-raises the interrupt (harmless). A `CancelledError` at shutdown is not an `Exception`, so the repo row keeps `running`. `summary()` reports `waiting_approval` from the checkpoint even if the repo row says otherwise. `history()` lists checkpoints newest first.

### graph/serde.py
**Purpose** `JsonPlusSerializer(allowed_msgpack_modules=[...])` for every checkpointer this service builds.
**Why it exists separately** `container.py`, `migrate.py` and the tests must agree on one serializer.
**Inputs-outputs** Returns a serializer that round-trips `ToolCallRecord`, `ApprovalRequest`, `ApprovalDecision`, `QueryResult`, `RunStatus`.
**Collaborators** `AsyncPostgresSaver(pool, serde=...)`, `MemorySaver(serde=...)`.
**Extension points** Register any new model stored in `AnalystState`.
**Gotchas** Forgetting a registration shows up as a serialization error at checkpoint time, not at compile time. Messages (`AIMessage`, `ToolMessage`) are handled by LangGraph itself and need no entry.

### graph/nodes/plan.py
**Purpose** One LLM call with tools bound; `step += 1`.
**Why it exists separately** The only node that talks to the model, so the only one touching `agent_steps_total`.
**Inputs-outputs** `state.messages`; returns `{"messages": [AIMessage], "step": step + 1}`.
**Collaborators** `build_system_prompt(step, max_steps)`, `deps.llm.bind_tools(TOOLS)`.
**Extension points** Model routing (a different model for code) would be chosen here; `CODER_MODEL` exists in settings for that and is unused.
**Gotchas** The system prompt is rebuilt every step so the "N remaining" line is current. `bind_tools` is called once at node construction; `ScriptedLLM.bind_tools` returns self.

### graph/nodes/tools.py
**Purpose** Execute the planner's tool call, gate it, record the trajectory.
**Why it exists separately** All side effects of the agent pass through here; approval gating needs the warehouse (EXPLAIN), which a router cannot call.
**Inputs-outputs** Last `AIMessage.tool_calls`; returns `ToolMessage`s, one `ToolCallRecord`, cleared approval fields, optional `last_query_result` and `artifacts`.
**Collaborators** `guard_select`, `needs_sql_approval`, `needs_code_approval`, `deps.warehouse`, `deps.sandbox`.
**Extension points** New tool: add a name in `services/planner.py` `TOOLS`, a branch in `dispatch`; return `{"pending_approval": ...}` to gate it.
**Gotchas** Only the first tool call runs; extras get `ONE_TOOL_PER_TURN`. When `approval_decision` is set the EXPLAIN gate is skipped entirely, and an `edited_input` is re-guarded (rejection returns an error to the model). Every exception from a tool becomes a tool error message, including `SandboxError`. `data.json` is only written when a `run_sql` has succeeded earlier in the run. `pending_approval` returns early without a `ToolMessage`, so the tool call stays open until the gated tool actually runs.

### graph/nodes/approval.py
**Purpose** `interrupt(request.model_dump())`; apply the decision on resume.
**Why it exists separately** The interrupt must be in its own node so the checkpoint's `next` is `("approval",)` and resume re-runs only this node.
**Inputs-outputs** `pending_approval` in; `approval_decision`, cleared `pending_approval`, and `human_edit`/`human_reject` records out. Rejection sets `status=cancelled` and an answer.
**Collaborators** `ApprovalDecision.model_validate(raw)`; `trajectory.requires_approval` reads the marker names.
**Extension points** Approval kinds beyond `sql`/`code` need `APPROVAL_KINDS` in `trajectory.py` updated too.
**Gotchas** On resume LangGraph re-executes the node from the top; code before `interrupt()` runs twice. The resume payload is a dict, so invalid bodies fail inside the graph task (run marked `failed`), not with a 4xx. `human_edit` is recorded only when `edited_input` differs from the proposal.

### graph/nodes/finalize.py
**Purpose** `finalize` lifts the answer out of `final_answer` (or plain text); `budget_exceeded` fails the run.
**Why it exists separately** Terminal states are separate nodes so `status` is checkpointed before `END`.
**Inputs-outputs** Returns `status`, `answer`, a `final_answer` `ToolCallRecord`, and a closing `ToolMessage("ok")`.
**Collaborators** `last_tool_calls`, `AGENT_RUNS_TOTAL`.
**Extension points** Post-processing of the answer (formatting, redaction) belongs here.
**Gotchas** Without the closing `ToolMessage` a later resume would hit a dangling tool call. A plain-text reply with no tools counts as the answer and completes the run. `BUDGET_EXCEEDED` prefix in the answer is what tests and operators grep for.

### services/planner.py
**Purpose** Tool names, Anthropic-format tool schemas, system prompt with the budget line.
**Why it exists separately** Prompt and tool contract are pure data, unit-tested without a model.
**Inputs-outputs** `build_system_prompt(step, max_steps) -> str`; `TOOLS` list passed straight to `bind_tools`.
**Collaborators** `plan.py`, `tools.py` (names, `DATA_FILE`), `build.py` (`FINAL_ANSWER`).
**Extension points** Tool descriptions are the main lever on trajectory quality; changing them requires an eval re-run per the PR checklist.
**Gotchas** Tool schemas use `input_schema` (Anthropic format), not OpenAI `parameters`; `ChatAnthropic.bind_tools` passes them through. `DATA_FILE` is `data.json`, although the sandbox Dockerfile comments still say CSV.

### services/sql_guard.py
**Purpose** Accept exactly one read-only `SELECT`/`WITH`/`EXPLAIN`; return canonical Postgres SQL.
**Why it exists separately** Pure function over a sqlglot AST; layer one of two (the role and `READ ONLY` txn are layer two).
**Inputs-outputs** Raw SQL in; `GuardVerdict(ok, reason, normalized_sql)` out.
**Collaborators** `tools.run_sql`, both for the model's SQL and a human's `edited_input`.
**Extension points** `DENIED_FUNCTIONS`, `_WRITE_NODES`.
**Gotchas** `EXPLAIN` is peeled off with a regex because sqlglot parses it as an opaque `Command`; the prefix is re-attached to the normalized SQL. Normalisation upper-cases keywords, so `FakeWarehouse.executed` holds `SELECT COUNT(*) AS n FROM orders`, not the model's text. A write keyword inside a string literal is fine; a write inside a CTE is rejected.

### services/approval.py
**Purpose** `needs_sql_approval(rows, threshold)`, `needs_code_approval(env, always)`, `plan_rows_scanned(plan)`.
**Why it exists separately** Policy is pure and unit-tested; the EXPLAIN reader is here so `warehouse.py` stays thin.
**Inputs-outputs** Ints and strings in; bools and an int out.
**Collaborators** `tools.py`, `warehouse.estimate_rows`.
**Extension points** Cost-based gating would replace `plan_rows_scanned` with a reader of `Total Cost`.
**Gotchas** Threshold is inclusive (`>=`), ADR-002 says "above". `plan_rows_scanned` takes the widest node, not the root: an aggregate outputs one row but scans many. An estimate of `None` never gates.

### services/budget.py
**Purpose** `StepBudget.remaining/is_exhausted`, `should_stop(state, max_steps)`.
**Why it exists separately** Shared by the router and the prompt builder.
**Inputs-outputs** `step` count in; ints and bools out.
**Collaborators** `build.route_after_plan`, `planner.build_system_prompt`.
**Extension points** Token or wall-clock budgets would be added as sibling predicates.
**Gotchas** A step is one planner call, not one tool call. `is_exhausted` is `step >= max_steps`, checked after the planner has already incremented, so `max_steps` LLM calls happen before the run fails.

### adapters/db.py
**Purpose** psycopg `AsyncConnectionPool` with the options `AsyncPostgresSaver` requires.
**Why it exists separately** The checkpointer and the run repository share one pool and one `search_path`.
**Inputs-outputs** DSN in; unopened pool out (`open=False`).
**Collaborators** `container.build_container`, `migrate`, `PostgresRunRepository`.
**Extension points** `max_size` parameter.
**Gotchas** `autocommit=True`, `prepare_threshold=0` and `row_factory=dict_row` are what the checkpointer needs; `Container.start` reads `row["t"]` and would break with tuple rows. `search_path=checkpoints,public` is why the application SQL always says `public.runs`.

### adapters/migrate.py
**Purpose** Apply `migrations/*.sql` in filename order, record them, then `AsyncPostgresSaver.setup()`.
**Why it exists separately** Runs as its own compose service and in CI before the API starts.
**Inputs-outputs** DSN and optional directory in; list of files applied now out.
**Collaborators** `make_pool`, `make_serde`.
**Extension points** Add `0002_*.sql`; the tracking table is `public.schema_migrations`.
**Gotchas** Each file runs as one `conn.execute` in autocommit mode, so a half-failed file is not rolled back. The directory lookup tries the source checkout first, then `/app/migrations` (container layout). Idempotent: the integration test runs it twice.

### adapters/runs.py
**Purpose** `PostgresRunRepository` over `public.runs` and `public.eval_runs`.
**Why it exists separately** Run metadata is a read model next to the checkpoints, queryable without LangGraph.
**Inputs-outputs** `RunRow` frozen dataclass; `update_status` uses `COALESCE` for answer and `GREATEST` for steps.
**Collaborators** `RunDriver`, `tests/evals/run.py` (`record_eval`).
**Extension points** `list_recent` is implemented and ready for a `GET /runs` that does not exist.
**Gotchas** `update_status` never lowers `steps` and never clears `answer`. `tests/fakes.MemoryRunRepository` mirrors these semantics and must stay in sync.

### adapters/warehouse.py
**Purpose** `AsyncpgWarehouse`: schema introspection, EXPLAIN estimate, guarded SELECT.
**Why it exists separately** The only module using the read-only DSN; asyncpg, not psycopg, so it cannot share the owner pool.
**Inputs-outputs** `describe_schema()` text with table and column comments; `estimate_rows(sql)`; `run_select(sql, max_rows, timeout_ms)` with `jsonable()` cells.
**Collaborators** `plan_rows_scanned`, `tools.py`.
**Extension points** `schema` constructor arg (default `public`) scopes introspection.
**Gotchas** The SQL is wrapped as `SELECT * FROM (sql) AS q LIMIT max_rows + 1`, so an `EXPLAIN` that passed the guard fails here. `SET LOCAL statement_timeout` is interpolated as an int (no bind params allowed). `Decimal` becomes `float`, dates become ISO strings, so the model sees JSON-safe values. Pool opens lazily on first use; `close()` is called by `Container.close`.

### adapters/sandbox_docker.py
**Purpose** One container per execution via the Docker SDK, files through tar archives.
**Why it exists separately** All blocking SDK calls are isolated in `_run_sync` and run with `asyncio.to_thread`.
**Inputs-outputs** `code`, `inputs` dict of text files, timeout in; `SandboxResult` out. Helpers `build_input_tar` and `extract_artifacts` are pure.
**Collaborators** `tools.execute_code`, `infra/docker/sandbox/Dockerfile`.
**Extension points** Container flags in `_create`; `MAX_ARTIFACT_BYTES`; `ENTRYPOINT` poll budget.
**Gotchas** The container command overrides the image `CMD` with `sh -c` that waits for `.ready`; if the tar never arrives it exits 125 after about 10 s. Inputs must be text (`str.encode`), so binary inputs are not supported. On timeout, artifacts are not collected. `get_archive` fails if `out/` was never created (code died before `mkdir`), which is logged at debug and yields no artifacts. `docker.from_env()` is created lazily; a missing daemon surfaces as `SandboxError` on first use, which the tools node turns into a tool error.

### adapters/sandbox_e2b.py
**Purpose** Hosted sandbox with the same contract as the Docker adapter.
**Why it exists separately** ADR-003 option 4; chosen by `SANDBOX_BACKEND=e2b`.
**Inputs-outputs** Same as Docker; writes `/workspace/main.py` and inputs, runs `python main.py`, reads `/workspace/out`.
**Collaborators** `e2b_code_interpreter.Sandbox` (optional extra, lazy import).
**Extension points** Timeout mapping (`timeout_s + 30` for the sandbox lifetime).
**Gotchas** Unverified against the live API: no integration test exercises it. Timeout detection is by exception class name containing "timeout". The import error is raised per call, not at startup.

### adapters/llm.py
**Purpose** `ChatAnthropic` with the configured key, model and optional `base_url`.
**Why it exists separately** The llm-gateway project sits in front of Anthropic by setting `ANTHROPIC_BASE_URL`.
**Inputs-outputs** `Settings` and a model name in; a `BaseChatModel` out.
**Collaborators** `container.build_container` (planner model only).
**Extension points** Temperature, `MAX_TOKENS`.
**Gotchas** `temperature=0` for reproducible trajectories; `timeout=None` means the planner step can hang on a slow gateway with no bound other than the HTTP client's defaults.

### api/app.py, api/routes.py, api/schemas.py
**Purpose** FastAPI factory, eight routes, request/response bodies.
**Why it exists separately** `create_app(lifespan=False)` lets tests install their own `RunDriver` on `app.state` without a database.
**Inputs-outputs** See [api.md](api.md). Every mutating endpoint returns 202 and a `status=running` body.
**Collaborators** `RunDriver` from `request.app.state.driver`; `register_exception_handlers`.
**Extension points** New endpoint: add a `RunDriver` method, a schema, a route.
**Gotchas** `RunCreated`, `Accepted` and `RunDetail` carry both `thread_id` and `id` with the same value. `RunDetail.history` is a 200-char flattening of `tool_calls`, distinct from `GET /runs/{id}/history`, which lists checkpoints. `CheckpointEntry.created_at` is `Any`. The lifespan configures logging, so running the app with `lifespan=False` leaves structlog unconfigured.

### tests/fakes.py
**Purpose** `ScriptedLLM`, `FakeWarehouse`, `FakeSandbox`, `MemoryRunRepository`: no network, ever.
**Why it exists separately** Shared by unit tests, the API tests and the checkpointer integration test.
**Inputs-outputs** `tool_call(name, args, id)` builds a one-tool `AIMessage`; `ScriptedLLM(replies=[...])` repeats the last reply when the script runs out.
**Collaborators** `GraphDeps` accepts them directly because they satisfy the protocols structurally.
**Extension points** `FakeWarehouse(estimated_rows=...)` is how tests trigger the SQL gate.
**Gotchas** `ScriptedLLM._generate` copies the reply with `id=None`; reusing the same `AIMessage` object would be deduped by `add_messages`. `FakeWarehouse.run_select` always returns one row `[[42]]` regardless of SQL.

### tests/evals/trajectory.py
**Purpose** Pure assertions over the ordered tool calls plus `answer_matches`; `evaluate()` combines them into a `TaskResult`.
**Why it exists separately** ADR-004: grading is a pure function; the LLM only produces the path.
**Inputs-outputs** `extract_tool_calls(history)` takes the longest `tool_calls` list across snapshots; `evaluate(task, trajectory, answer, steps=, approval_requested=, status=, seconds=)`.
**Collaborators** `HUMAN_EDIT`/`HUMAN_REJECT` from the approval node; `run.py`.
**Extension points** New assertion type: add a function and a branch in `evaluate` (unknown types grade as failed).
**Gotchas** `precedes` is vacuously true when the second tool never runs. `answer_matches` for `number` accepts any number in the text within tolerance (relative if `< 1`, absolute otherwise, default 0.01). `set` is a case-insensitive substring check per item, so short codes such as `us` match inside unrelated words. `requires_approval` needs the runner's `approval_requested` flag and either the gated tool or a human marker in the trajectory.

### tests/evals/run.py
**Purpose** Run every task against the real container, grade, write `eval-results/`, optionally gate.
**Why it exists separately** The only eval file with I/O; everything it calls to grade is pure.
**Inputs-outputs** `--tasks`, `--limit`, `--auto-approve`, `--gate`, `--max-drop`; writes `<timestamp>.json` and `summary.md`, exit code 1 on gate failure.
**Collaborators** `build_container`, `build_graph` (rebuilt per task with `dataclasses.replace(deps, approval_row_threshold=...)` and the shared checkpointer), `resolve_oracle`, `evaluate`, `gate`, `runs.record_eval`.
**Extension points** `summarize()` is where new aggregate metrics go; `to_markdown()` is what CI posts.
**Gotchas** `resolve_oracle` overwrites `expected_answer.value` from `oracle_sql` (first column of every row for `set`, first cell otherwise). Without `--auto-approve` a gated task stays `waiting_approval` with no answer and fails. Tasks run sequentially. `p95_run_seconds` uses `sorted[round(0.95 n) - 1]`, which is the max for `n <= 10`.

### tests/evals/gate.py
**Purpose** `gate(summary, baseline, max_drop) -> (passed, message)` on `task_success_rate`.
**Why it exists separately** Pure, unit-tested, independent of how the summary was produced.
**Inputs-outputs** Two dicts and a float; a bool and a printable line.
**Collaborators** `run.main`, `Makefile eval-gate`, CI.
**Extension points** Gate on more metrics by extending `METRIC` to a list.
**Gotchas** Only the drop is checked; improvements always pass. `baseline.json` is a placeholder (0.8, `n=25`) until the first real run. On pull requests CI compares a 10-task run against the 25-task baseline.
