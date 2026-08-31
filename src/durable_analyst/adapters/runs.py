"""psycopg implementation of ``RunRepository`` over the shared async pool."""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from psycopg_pool import AsyncConnectionPool

from durable_analyst.domain.models import RunStatus


@dataclass(frozen=True)
class RunRow:
    """One ``runs`` row."""

    thread_id: str
    question: str
    status: RunStatus
    answer: str | None
    steps: int
    created_at: datetime
    updated_at: datetime


def _row(rec: dict[str, Any]) -> RunRow:
    return RunRow(
        thread_id=rec["thread_id"],
        question=rec["question"],
        status=RunStatus(rec["status"]),
        answer=rec["answer"],
        steps=rec["steps"],
        created_at=rec["created_at"],
        updated_at=rec["updated_at"],
    )


class PostgresRunRepository:
    """Tables are fully qualified: the pool's search_path starts with ``checkpoints``."""

    def __init__(self, pool: AsyncConnectionPool[Any]) -> None:
        self._pool = pool

    async def create(self, thread_id: str, question: str) -> None:
        """Insert a run in ``running`` state."""
        async with self._pool.connection() as conn:
            await conn.execute(
                "INSERT INTO public.runs (thread_id, question, status) VALUES (%s, %s, %s)",
                (thread_id, question, RunStatus.RUNNING.value),
            )

    async def update_status(
        self, thread_id: str, status: RunStatus, *, answer: str | None = None, steps: int = 0
    ) -> None:
        """Record the latest status/answer/steps the graph reached."""
        async with self._pool.connection() as conn:
            await conn.execute(
                "UPDATE public.runs SET status = %s, answer = COALESCE(%s, answer), "
                "steps = GREATEST(steps, %s), updated_at = now() WHERE thread_id = %s",
                (status.value, answer, steps, thread_id),
            )

    async def get(self, thread_id: str) -> RunRow | None:
        """Fetch one run or ``None``."""
        async with self._pool.connection() as conn:
            cur = await conn.execute("SELECT * FROM public.runs WHERE thread_id = %s", (thread_id,))
            rec = await cur.fetchone()
        return _row(rec) if rec else None

    async def list_recent(self, limit: int = 20) -> Sequence[RunRow]:
        """Newest runs first."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "SELECT * FROM public.runs ORDER BY created_at DESC LIMIT %s", (limit,)
            )
            recs = await cur.fetchall()
        return [_row(r) for r in recs]

    async def record_eval(self, thread_id: str, task_id: str, passed: bool, result: Any) -> None:
        """Persist one eval task outcome (ADR-004)."""
        async with self._pool.connection() as conn:
            await conn.execute(
                "INSERT INTO public.eval_runs (thread_id, task_id, passed, result) "
                "VALUES (%s, %s, %s, %s::jsonb)",
                (thread_id, task_id, passed, json.dumps(result, default=str)),
            )
