# Trajectory evals

The eval runs the real graph (real model, real Postgres, real sandbox) over `tests/evals/tasks.jsonl`, then grades each run with pure functions over the checkpoint history (ADR-004). Code: `tests/evals/run.py` (I/O), `trajectory.py` (grading), `gate.py` (CI verdict).

## Task file format

One JSON object per line in `tests/evals/tasks.jsonl`.

```json
{
  "id": "approval_full_items_scan",
  "question": "Count all order line items by scanning the whole order_items table.",
  "oracle_sql": "SELECT count(*) FROM order_items",
  "approval_row_threshold": 1000,
  "expected_answer": {"type": "number", "value": null, "tolerance": 0},
  "assertions": [
    {"type": "precedes", "first": "describe_schema", "second": "run_sql"},
    {"type": "requires_approval", "kind": "sql"},
    {"type": "never_calls", "tool": "execute_code"},
    {"type": "max_steps", "n": 8}
  ]
}
```

| Field | Required | Meaning |
|---|---|---|
| `id` | yes | Task name; also part of the `thread_id` (`eval-<id>-<8 hex>`) |
| `question` | yes | The user message |
| `oracle_sql` | no | Run by the runner against the seeded warehouse through `container.warehouse.run_select`; its result overwrites `expected_answer.value` (first column of every row for `set`, first cell of the first row otherwise). Truth comes from the database, so the seed can change without editing tasks |
| `approval_row_threshold` | no | Per-task override of `GraphDeps.approval_row_threshold`; the runner rebuilds the graph with `dataclasses.replace` and the shared checkpointer |
| `expected_answer` | yes | `{type, value, tolerance?}`, see below |
| `assertions` | yes | List of assertion objects, see below |

### `expected_answer` types (`answer_matches`)

| `type` | Passes when | Notes |
|---|---|---|
| `number` | some number in the answer text is within tolerance of `value` | Numbers are extracted with a regex, thousands separators dropped. `tolerance < 1` is relative, otherwise absolute; default 0.01. `value: null` after oracle resolution fails |
| `set` | every item in `value` appears, case-insensitive, as a substring of the answer | Substring match: `us` also matches inside `customers` |
| `text` | `value` appears, case-insensitive, as a substring | Used for top-1 answers and chart file names |

### Assertion types (`evaluate`)

| `type` | Fields | Passes when |
|---|---|---|
| `precedes` | `first`, `second` | the first `first` call index is before the first `second` call; vacuously true if `second` never runs; false if only `second` runs |
| `never_calls` | `tool` | `tool` does not appear in the trajectory |
| `max_steps` | `n` | planner steps (`state.step`) `<= n` |
| `requires_approval` | `kind` (`sql` or `code`) | the runner observed an interrupt, and the gated tool (`run_sql` or `execute_code`) ran afterwards or a `human_edit`/`human_reject` marker exists |

Unknown assertion types grade as failed. A task **succeeds** only if every assertion passes and the answer matches.

## The 25 tasks

| Group | Count | Tasks | Assertions |
|---|---|---|---|
| SQL-only, exact count (`number`, tolerance 0) | 10 | `count_customers`, `count_orders`, `count_products`, `count_order_items`, `country_count`, `delivered_orders`, `cancelled_orders`, `us_customers`, `orders_2023`, `customers_without_orders` | schema before SQL, never `execute_code`, `max_steps 8` |
| SQL-only, aggregate (`number`, tolerance 0.001) | 2 | `total_units_sold`, `gross_revenue` | same |
| SQL-only, distinct values (`set`) | 3 | `countries_set`, `categories_set`, `statuses_set` | same |
| SQL-only, top-1 (`text`, oracle-filled) | 2 | `top_country`, `top_category_by_products` | same |
| Code required: statistics (`number`, tolerance 0.02 to 0.05) | 3 | `median_line_value`, `p90_quantity`, `stddev_quantity` | schema before SQL, SQL before `execute_code`, `max_steps 10` |
| Code required: charts (`text` = file name, no oracle) | 2 | `chart_orders_by_status`, `chart_monthly_orders` | same |
| SQL approval (`approval_row_threshold: 1000`) | 3 | `approval_full_items_scan`, `approval_orders_total`, `approval_items_per_order` | schema before SQL, `requires_approval sql`, never `execute_code`, `max_steps 8` |

Total: 10 + 2 + 3 + 2 + 3 + 2 + 3 = 25. The warehouse is the deterministic seed in `scripts/seed_demo_db.sql` (200 customers, 50 products, 2000 orders, 6000 order items; every "random" value is a hash of the row number). The approval tasks work because `order_items` has 6000 rows and the widest EXPLAIN node of a full scan estimates about that many, above the per-task threshold of 1000 and far below the default 100000.

## Metrics (`run.summarize`)

| Key | Definition |
|---|---|
| `n` | tasks run |
| `task_success_rate` | tasks with `success` (all assertions and answer) / `n`. The gated metric |
| `answer_accuracy` | tasks with `answer_ok` / `n`, regardless of assertions |
| `assertion_pass_rate` | passed assertions / all assertions across tasks (1.0 if none) |
| `mean_steps` | `statistics.fmean` of planner steps |
| `approval_compliance` | passed `requires_approval` assertions / all of them (1.0 if the task set has none) |
| `budget_violations` | count of failed `max_steps` assertions |
| `p95_run_seconds` | `sorted(seconds)[max(round(0.95 n) - 1, 0)]`, rounded to 2 decimals; equals the max for `n <= 10` |
| `tasks` | every `TaskResult` (`task_id`, `success`, `answer_ok`, `assertions`, `steps`, `tools`, `answer`, `status`, `approval_requested`, `seconds`) |
| `task_ids` | ids in run order |

Outputs: `eval-results/<UTC timestamp>.json` (the summary) and `eval-results/summary.md` (metric table plus one row per task). Each task is also inserted into `public.eval_runs` through `RunRepository.record_eval`.

## Running

Prerequisites: Postgres seeded and migrated, the sandbox image, and `ANTHROPIC_API_KEY` (or `ANTHROPIC_BASE_URL` to a gateway).

```bash
make dev && make sandbox-image                 # or: psql -f scripts/seed_demo_db.sql; make migrate
make eval                                      # python -m tests.evals.run --tasks tests/evals/tasks.jsonl
make eval-gate                                 # ... --gate tests/evals/baseline.json --max-drop 0.05
uv run python -m tests.evals.run --limit 5 --auto-approve
```

Flags (`run.parse_args`):

| Flag | Effect |
|---|---|
| `--tasks PATH` | task file (default `tests/evals/tasks.jsonl`) |
| `--limit N` | first N tasks only, in file order |
| `--auto-approve` | when a run interrupts, resume with `{"approved": true, "reason": "eval auto-approve"}` until it finishes. Without it the runner stops at the first interrupt; the task records `status=waiting_approval`, no answer, and fails |
| `--gate PATH` | compare against a baseline JSON after the run; exit 1 on failure |
| `--max-drop F` | allowed drop in `task_success_rate` (default 0.05) |

Runs are sequential; each task gets its own `thread_id` and its history is read back with `aget_state_history`. The runner uses the real `Container` (`build_container(get_settings())`), so `.env` applies: `ENV=test` or `dev` keeps the code gate off, which is why only the SQL tasks assert `requires_approval`.

### CI

`.github/workflows/ci.yml` job `eval-gate`: Postgres service, `psql -f scripts/seed_demo_db.sql`, `make sandbox-image`, `python -m durable_analyst.adapters.migrate`, then

```
python -m tests.evals.run --tasks tests/evals/tasks.jsonl --gate tests/evals/baseline.json --max-drop 0.05 --auto-approve [--limit 10 on pull requests]
```

`eval-results/` is uploaded as an artifact and `summary.md` is posted as a sticky PR comment. When `ANTHROPIC_API_KEY` is not available (forks, dependabot) the job logs a warning and skips.

## Gate semantics (`gate.py`)

```
drop = baseline.task_success_rate - summary.task_success_rate
pass if drop <= max_drop
```

Only `task_success_rate` is gated. Improvements always pass. The message printed is `gate PASS|FAIL: task_success_rate 0.760 vs baseline 0.800 (drop +0.040, allowed 0.050)`.

## Baseline policy

`tests/evals/baseline.json` holds `task_success_rate` and `n`. It is currently a placeholder (`0.8`, `n: 25`, with a `_note`) until the first real run; the README results table is likewise pending. Per the PR template, any change to the graph, prompt or tool schemas requires an eval re-run with results in the PR, and the baseline is updated deliberately from a full 25-task run on `main`, never regenerated to make a failing gate green. Pull requests run 10 tasks and are compared to the full-set baseline, so a PR number is noisier than the baseline it is measured against.

## Limits

- One sensible path is encoded. A legitimate different route (for example computing a percentile in SQL where the task says Python) fails an ordering assertion. Assertions are kept to ordering, exclusion, budget and approval for that reason.
- Answer matching is lenient on purpose: any number in the text within tolerance passes `number`, and `set`/`text` are substring checks. A verbose answer can pass by accident.
- The chart tasks only check that the file name appears in the answer; the PNG is not inspected.
- `max_steps` in tasks (8 or 10) is tighter than the service default (12); a task can fail the budget assertion without the run failing.
- `execute_code` sees at most `MAX_ROWS` rows (500 by default); statistics tasks have tolerances for that reason, but a question that needs all 6000 rows in pandas cannot be answered exactly.
- `--limit 10` on PRs is a smoke run against a 25-task baseline; `p95_run_seconds` is the max for that size.
- Each run costs real model calls and wall-clock time (sandbox cold start about 1 s); there is no caching or parallelism.
- The eval bypasses `RunDriver`, so `agent_runs_total{status="cancelled"}` is never incremented during evals and HTTP behaviour is not exercised; the API is covered by `tests/unit/test_api.py` with a scripted model instead.
