# ADR-004: Trajectory evals grade the path, not just the answer

Status: Accepted · Date: 2026-12-01

## Context
An analyst agent can reach the right number by luck (a huge scan, ten retries,
a hallucinated column that happened to exist). Final-answer accuracy alone
rewards that. What we actually want is a bounded, sensible path: inspect the
schema before querying, query before computing, ask for approval when required,
finish within a step budget.

## Options considered
1. **Answer-only eval.** Cheap; blind to cost, safety and flakiness.
2. **LLM-judge the transcript.** Expensive, noisy, hard to gate on.
3. **Trajectory assertions from checkpoints**: for each task, expected tool
   order constraints (`describe_schema` before `run_sql`, `run_sql` before
   `execute_code`), forbidden tools, a step budget, an approval expectation, and
   a final-answer check (numeric tolerance or set equality) read directly from
   the LangGraph checkpoint history.

## Decision
Option 3. `tests/evals/tasks.jsonl` holds 25 tasks over the demo e-commerce
schema. `tests/evals/trajectory.py` loads the checkpoint history for a thread,
extracts the ordered tool calls, and evaluates pure assertion functions
(`precedes`, `never_calls`, `max_steps`, `requires_approval`, `answer_matches`).
`make eval` reports per-task pass/fail per assertion plus aggregate rates
(task success, mean steps, approval compliance, budget violations) and
`--gate` fails CI on a drop beyond the baseline band.

## Consequences
+ Every assertion is a pure function with unit tests; the LLM is only in the
  loop to produce the trajectory.
+ Step budget violations and tool misuse become numbers on the README.
- The task set encodes one "sensible" path; a legitimately different path can
  fail an ordering assertion. Assertions are kept minimal for that reason.
