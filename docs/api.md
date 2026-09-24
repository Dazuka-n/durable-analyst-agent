# HTTP API

Base URL in the dev stack: `http://localhost:8000`. No authentication. Bodies are JSON. Shapes come from `src/durable_analyst/api/schemas.py` and `domain/models.py`; routes from `api/routes.py`. FastAPI also serves `/docs` and `/openapi.json`.

## Conventions

- `X-Request-ID`: send one and it is bound to every log line of the request and echoed back; omit it and the server generates a 12-hex id and returns it in the same header.
- Mutating endpoints (`POST /runs`, `/approve`, `/resume`) return `202 Accepted` immediately; the graph runs in a background task. Poll `GET /runs/{thread_id}`.
- `thread_id` and `id` are the same value in every body; `id` exists for generic clients.
- Run status values (`RunStatus`): `running`, `waiting_approval`, `completed`, `failed`, `cancelled`.

### Error body

Every `AppError` and every unhandled exception returns:

```json
{"error": "run abc not found", "type": "NotFoundError", "request_id": "3f9c1a2b7d4e"}
```

| Status | `type` | When |
|---|---|---|
| 404 | `NotFoundError` | unknown `thread_id`, or unknown artifact name |
| 409 | `ApprovalRequiredError` | `approve` on a run that is not waiting; `resume` on a run that has finished |
| 422 | (FastAPI default body `{"detail": [...]}`) | request validation, e.g. empty `question` |
| 500 | `InternalError` | anything unexpected; message is hidden, traceback is logged |
| 500 | `AppError` | startup failures such as missing migrations never reach a request; the process exits |

## Endpoints

### POST /runs

Start a run.

Request (`RunCreate`):

```json
{"question": "How many orders were delivered in 2024?"}
```

`question`: 1 to 4000 characters.

Response `202` (`RunCreated`):

```json
{"thread_id": "9b1deb4d3b7d4bad9bdd2b0d7b3dcb6d", "id": "9b1deb4d3b7d4bad9bdd2b0d7b3dcb6d", "status": "running"}
```

### GET /runs/{thread_id}

Current state: repository row merged with the live checkpoint.

Response `200` (`RunDetail`):

```json
{
  "thread_id": "9b1d...",
  "id": "9b1d...",
  "status": "waiting_approval",
  "question": "Average order value per country for all orders, and plot it",
  "answer": null,
  "steps": 3,
  "pending_approval": {
    "kind": "sql",
    "proposal": "SELECT c.country, AVG(...) FROM orders o JOIN ... GROUP BY c.country",
    "reason": "estimated scan of 6000 rows >= 1000",
    "estimated_rows": 6000
  },
  "tool_calls": [
    {"step": 1, "tool": "describe_schema", "args": {}, "result_preview": "customers(id integer, ...)", "elapsed_ms": 12, "error": null}
  ],
  "history": [
    {"step": 1, "tool": "describe_schema", "summary": "customers(id integer, ..."}
  ],
  "created_at": "2026-12-01T10:00:00.000000Z",
  "updated_at": "2026-12-01T10:00:04.000000Z"
}
```

- `pending_approval` (`ApprovalRequest`) is non-null only while `status` is `waiting_approval`. `kind` is `sql` or `code`; `estimated_rows` is set for `sql` only.
- `tool_calls` (`ToolCallRecord[]`) is the full trajectory, including `human_edit`, `human_reject` and `final_answer` pseudo-tools. `result_preview` is at most 4000 characters.
- `history` is the same list flattened to `{step, tool, summary}` with `summary` cut at 200 characters (the error text when the call failed).
- `status` is `waiting_approval` whenever the checkpoint holds an interrupt, otherwise the repository value. A run killed mid-step keeps `running` until resumed.
- Terminal answers: `completed` has the model's answer; `failed` has `BudgetExceeded: N steps used without a final answer` or `error: ...`; `cancelled` has `Rejected by human: <reason>`.

### POST /runs/{thread_id}/approve

Answer a pending approval.

Request (`ApproveBody`):

```json
{"approved": true, "edited_input": "SELECT ... LIMIT 1000", "reason": "capped the scan"}
```

- `approved` required. `edited_input` replaces the proposal (SQL is re-guarded; code runs as given). `reason` is recorded on rejection.
- A `human_edit` record is added only when `edited_input` differs from the proposal. Rejection ends the run as `cancelled`.

Response `202` (`Accepted`): `{"thread_id": "...", "id": "...", "status": "running"}`. `409` if the run is not waiting.

### POST /runs/{thread_id}/resume

Continue from the last checkpoint after a crash. No body.

Response `202` (`Accepted`). `409` with `ApprovalRequiredError` when the checkpoint has nothing left to run. Resuming a run that is waiting for approval re-raises the interrupt and leaves it waiting.

### GET /runs/{thread_id}/history

Checkpoint list, newest first.

Response `200` (`CheckpointEntry[]`):

```json
[
  {"checkpoint_id": "1efb...", "step": 6, "source": "loop", "next": [], "tool_calls": ["describe_schema", "run_sql", "final_answer"], "created_at": "2026-12-01T10:00:09.1Z"},
  {"checkpoint_id": "1efa...", "step": 5, "source": "loop", "next": ["finalize"], "tool_calls": ["describe_schema", "run_sql"], "created_at": "..."}
]
```

`step` and `source` are LangGraph checkpoint metadata (`source` is `input`, `loop` or `update`), not planner steps. `tool_calls` is the trajectory as of that checkpoint.

### GET /runs/{thread_id}/artifacts/{name}

Raw bytes of a file the sandbox wrote to `/workspace/out/`. `Content-Type` is guessed from the name (`image/png`, `text/plain`, otherwise `application/octet-stream`). `404` if the run or the name is unknown. Artifact names are listed in the `execute_code` tool result (`artifacts` array in `result_preview`).

### GET /healthz

`200 {"status": "ok"}`. Liveness only; it does not check Postgres or Docker.

### GET /metrics

Prometheus text format: `agent_runs_total{status}`, `agent_steps_total`, `agent_tool_latency_seconds{tool}`, `agent_sandbox_runs_total{outcome}`.

## curl walkthrough

Mirrors `scripts/demo.sh`. Needs `make dev` running and `jq`.

```bash
API=http://localhost:8000

# 1. start a run that needs a plot (execute_code) and therefore, with the gate on, an approval
id=$(curl -sf -X POST "$API/runs" -H 'content-type: application/json' \
  -H 'X-Request-ID: demo-1' \
  --data '{"question": "Average order value per country for all orders, and plot it"}' \
  | jq -r .thread_id)

# 2. poll until the graph pauses
until [ "$(curl -sf "$API/runs/$id" | jq -r .status)" = waiting_approval ]; do sleep 1; done
curl -sf "$API/runs/$id" | jq .pending_approval

# 3. approve (or reject with {"approved": false, "reason": "..."}, or edit with "edited_input")
curl -sf -X POST "$API/runs/$id/approve" -H 'content-type: application/json' \
  --data '{"approved": true, "reason": "demo"}'

# 4. wait for completion and read the answer and the path
until [ "$(curl -sf "$API/runs/$id" | jq -r .status)" = completed ]; do sleep 1; done
curl -sf "$API/runs/$id" | jq -r '.answer, (.history[] | "\(.step)\t\(.tool)\t\(.summary)")'

# 5. artifacts, if the code wrote any
curl -sf "$API/runs/$id" | jq -r '.tool_calls[] | select(.tool=="execute_code") | .result_preview' | jq .artifacts
curl -sf -o chart.png "$API/runs/$id/artifacts/avg_order_value.png"
```

In `ENV=dev` with `ALWAYS_APPROVE_CODE=false` the code gate is off, so step 2 only pauses if the SQL gate fires (`APPROVAL_ROW_THRESHOLD`, default 100000, is above the 6000-row demo tables). Set `ALWAYS_APPROVE_CODE=true` or lower the threshold to see the interrupt.

### Crash and resume

Mirrors `scripts/crash_demo.sh`.

```bash
id=$(curl -sf -X POST "$API/runs" -H 'content-type: application/json' \
  --data '{"question": "Top 5 product categories by revenue in 2024, excluding cancelled orders"}' | jq -r .thread_id)
sleep 4
curl -sf "$API/runs/$id" | jq '.history'          # steps so far
docker compose -f infra/docker/compose.yml restart api
until curl -sf "$API/healthz" >/dev/null; do sleep 1; done
curl -sf "$API/runs/$id" | jq -r .status           # still "running": the row lags the checkpoint
curl -sf -X POST "$API/runs/$id/resume"            # 202; 409 if it had already finished
# poll as above; approve if status becomes waiting_approval
curl -sf "$API/runs/$id/history" | jq '.[0]'       # newest checkpoint; earlier steps were not repeated
```

### Error examples

```bash
curl -si "$API/runs/nope"                                   # 404 {"error":"run nope not found","type":"NotFoundError",...}
curl -si -X POST "$API/runs/$id/approve" -H 'content-type: application/json' --data '{"approved": true}'
                                                            # 409 {"type":"ApprovalRequiredError",...} when not waiting
curl -si -X POST "$API/runs" -H 'content-type: application/json' --data '{"question": ""}'
                                                            # 422 FastAPI validation body
```
