# ADR-001: LangGraph with a Postgres checkpointer for durable, resumable runs

Status: Accepted · Date: 2026-12-01

## Context
A data-analyst agent runs for minutes: plan, write SQL, run code, inspect
results, revise. Processes restart, users walk away mid-approval, and a
failure on step 9 should not redo steps 1 to 8. The agent state must survive
the process that created it.

## Options considered
1. **Hand-rolled loop with state in memory.** Simplest; a restart loses the run.
2. **Temporal / a workflow engine.** Durable, but the agent's unit of work is an
   LLM turn, and every tool call would become an activity with its own
   serialisation rules. Heavy for one service.
3. **LangGraph `StateGraph` with `AsyncPostgresSaver`.** Every super-step is
   checkpointed; a run is addressed by `thread_id`; `interrupt()` pauses and the
   same graph resumes with `Command(resume=...)` from any process.

## Decision
Option 3. The graph lives in `graph/`, the checkpointer is `AsyncPostgresSaver`
over the same Postgres that holds run metadata and eval results (separate
schema). Nodes are thin: they call services; services depend on ports. A run is
`POST /runs` returning a `thread_id`; status and resume go through that id.

## Consequences
+ Crash mid-run: restart the service, `POST /runs/{id}/resume`, the graph
  continues from the last checkpoint with the same tool results.
+ Time-travel debugging: every checkpoint is queryable, which the trajectory
  eval uses to grade tool order.
- LangGraph is a framework dependency with its own release cadence; the graph
  definition is kept small and the business logic stays in plain services so a
  migration would touch one package.
