"""asyncpg implementation of ``DataWarehouse`` (read-only role + READ ONLY txn + timeout)."""

import datetime as dt
import decimal
import json
import time
import uuid
from typing import Any

import asyncpg

from durable_analyst.domain.models import ColumnInfo, QueryResult, SchemaDescription, TableInfo
from durable_analyst.services.approval import plan_rows_scanned

SCHEMA_SQL = """
SELECT c.table_name,
       c.column_name,
       c.data_type,
       obj_description(format('%I.%I', c.table_schema, c.table_name)::regclass) AS table_comment,
       col_description(format('%I.%I', c.table_schema, c.table_name)::regclass,
                       c.ordinal_position) AS column_comment
FROM information_schema.columns c
JOIN information_schema.tables t
  ON t.table_schema = c.table_schema AND t.table_name = c.table_name
WHERE c.table_schema = $1 AND t.table_type = 'BASE TABLE'
ORDER BY c.table_name, c.ordinal_position
"""


def jsonable(value: Any) -> Any:
    """Make an asyncpg cell JSON-serialisable (checkpoints and tool messages are JSON)."""
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, dt.date | dt.datetime | dt.time | uuid.UUID):
        return value.isoformat() if hasattr(value, "isoformat") else str(value)
    if isinstance(value, dt.timedelta):
        return value.total_seconds()
    if isinstance(value, bytes | memoryview):
        return bytes(value).hex()
    return value


def render_schema(tables: list[TableInfo]) -> str:
    """Compact one-line-per-table text for the model."""
    lines = []
    for t in tables:
        cols = ", ".join(
            f"{c.name} {c.data_type}" + (f" -- {c.comment}" if c.comment else "") for c in t.columns
        )
        suffix = f"  -- {t.comment}" if t.comment else ""
        lines.append(f"{t.name}({cols}){suffix}")
    return "\n".join(lines)


class AsyncpgWarehouse:
    """Pooled asyncpg access; the pool opens lazily on first use."""

    def __init__(self, dsn: str, *, schema: str = "public", pool_size: int = 4) -> None:
        self._dsn = dsn
        self._schema = schema
        self._pool_size = pool_size
        self._pool: asyncpg.Pool | None = None

    async def _get_pool(self) -> asyncpg.Pool:
        if self._pool is None:
            self._pool = await asyncpg.create_pool(
                self._dsn, min_size=1, max_size=self._pool_size, command_timeout=60
            )
        return self._pool

    async def close(self) -> None:
        """Close the pool if it was ever opened."""
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    async def describe_schema(self) -> SchemaDescription:
        """Tables, columns, types and comments of the configured schema."""
        pool = await self._get_pool()
        rows = await pool.fetch(SCHEMA_SQL, self._schema)
        by_table: dict[str, list[ColumnInfo]] = {}
        comments: dict[str, str | None] = {}
        for r in rows:
            by_table.setdefault(r["table_name"], []).append(
                ColumnInfo(
                    name=r["column_name"], data_type=r["data_type"], comment=r["column_comment"]
                )
            )
            comments[r["table_name"]] = r["table_comment"]
        tables = [TableInfo(name=n, columns=c, comment=comments[n]) for n, c in by_table.items()]
        return SchemaDescription(text=render_schema(tables), tables=tables)

    async def estimate_rows(self, sql: str) -> int:
        """Planner estimate of the widest node, from ``EXPLAIN (FORMAT JSON)`` (ADR-002)."""
        pool = await self._get_pool()
        async with pool.acquire() as conn, conn.transaction(readonly=True):
            raw = await conn.fetchval(f"EXPLAIN (FORMAT JSON) {sql}")
        plans = json.loads(raw) if isinstance(raw, str) else raw
        return plan_rows_scanned(plans[0]["Plan"])

    async def run_select(self, sql: str, max_rows: int, timeout_ms: int) -> QueryResult:
        """Run an already-guarded SELECT inside a READ ONLY transaction with a statement timeout."""
        pool = await self._get_pool()
        t0 = time.perf_counter()
        async with pool.acquire() as conn, conn.transaction(readonly=True):
            # SET LOCAL does not take bind parameters; timeout_ms is an int from settings.
            await conn.execute(f"SET LOCAL statement_timeout = {int(timeout_ms)}")
            # Fetch one extra row so truncation is reported honestly.
            records = await conn.fetch(f"SELECT * FROM ({sql}) AS q LIMIT {int(max_rows) + 1}")
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        truncated = len(records) > max_rows
        records = records[:max_rows]
        columns = list(records[0].keys()) if records else []
        rows = [[jsonable(v) for v in r.values()] for r in records]
        return QueryResult(
            columns=columns,
            rows=rows,
            row_count=len(rows),
            truncated=truncated,
            elapsed_ms=elapsed_ms,
        )
