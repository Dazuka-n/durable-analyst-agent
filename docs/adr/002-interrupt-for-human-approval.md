# ADR-002: Human approval via graph interrupts before any side-effecting step

Status: Accepted · Date: 2026-12-01

## Context
The agent writes SQL and executes Python. Reading is safe; some steps are not:
queries that scan a large table, code that writes files, or a final report
that will be sent onward. A human must be able to approve, edit or reject the
agent's proposed action and the run must wait indefinitely without holding a
process or a connection.

## Options considered
1. **Approve everything up front** (a policy string in the prompt). Not an
   approval, a wish.
2. **Poll a flag from inside the node** (sleep loop). Holds a worker, dies with it.
3. **`interrupt()` in the approval node**: the graph checkpoints, the API returns
   `status=waiting_approval` with the proposed action, and `Command(resume=
   decision)` continues the run later from any replica.

## Decision
Option 3. The tools node runs `EXPLAIN` first; when the estimated rows reach
`APPROVAL_ROW_THRESHOLD` it hands off to `graph/nodes/approval.py`, which calls
`interrupt(ApprovalRequest.model_dump())` before `run_sql`, and
always before `execute_code` in `prod`. The decision payload is
`ApprovalDecision(approved, edited_input, reason)`; an edited input replaces the
agent's proposal, which is recorded in the checkpoint so the trajectory eval
can see that a human intervened.

## Consequences
+ Waiting costs nothing: no process, no connection, just a checkpoint row.
+ The same mechanism gives "edit and continue", not just yes/no.
- Clients must handle the `waiting_approval` state; the API returns it
  explicitly and `GET /runs/{id}` shows the pending request.
