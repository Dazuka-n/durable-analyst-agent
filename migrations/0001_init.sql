-- Run metadata and eval results live next to the LangGraph checkpoints (ADR-001).
-- The checkpointer's own tables are created by AsyncPostgresSaver.setup() in schema "checkpoints".
CREATE SCHEMA IF NOT EXISTS checkpoints;

CREATE TABLE IF NOT EXISTS public.runs (
    thread_id   TEXT PRIMARY KEY,
    question    TEXT NOT NULL,
    status      TEXT NOT NULL,
    answer      TEXT,
    steps       INTEGER NOT NULL DEFAULT 0,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS runs_created_at_idx ON public.runs (created_at DESC);

CREATE TABLE IF NOT EXISTS public.eval_runs (
    id          BIGSERIAL PRIMARY KEY,
    thread_id   TEXT NOT NULL,
    task_id     TEXT NOT NULL,
    passed      BOOLEAN NOT NULL,
    result      JSONB NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
