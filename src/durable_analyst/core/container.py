"""Composition root: builds adapters from settings and wires the graph (no I/O until ``start``)."""

from dataclasses import dataclass
from typing import Any

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph.state import CompiledStateGraph
from psycopg_pool import AsyncConnectionPool

from durable_analyst.adapters.db import make_pool
from durable_analyst.adapters.llm import build_chat_model
from durable_analyst.adapters.runs import PostgresRunRepository
from durable_analyst.adapters.sandbox_docker import DockerSandbox
from durable_analyst.adapters.sandbox_e2b import E2BSandbox
from durable_analyst.adapters.warehouse import AsyncpgWarehouse
from durable_analyst.core.config import Settings
from durable_analyst.core.exceptions import AppError
from durable_analyst.domain.ports import CodeSandbox, DataWarehouse, RunRepository
from durable_analyst.graph.build import build_graph
from durable_analyst.graph.deps import GraphDeps
from durable_analyst.graph.serde import make_serde
from durable_analyst.graph.state import AnalystState


@dataclass
class Container:
    """Everything the API needs, built once per process."""

    settings: Settings
    pool: AsyncConnectionPool[Any]
    checkpointer: AsyncPostgresSaver
    runs: RunRepository
    warehouse: DataWarehouse
    sandbox: CodeSandbox
    deps: GraphDeps
    graph: CompiledStateGraph[AnalystState, None, AnalystState, AnalystState]

    async def start(self) -> None:
        """Open the pool and refuse to serve if migrations have not run."""
        await self.pool.open()
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT to_regclass('public.runs') AS t")
            row = await cur.fetchone()
        if row is None or row["t"] is None:
            raise AppError("database not migrated: run python -m durable_analyst.adapters.migrate")

    async def close(self) -> None:
        """Release connections."""
        if isinstance(self.warehouse, AsyncpgWarehouse):
            await self.warehouse.close()
        await self.pool.close()


def build_sandbox(settings: Settings) -> CodeSandbox:
    """Pick the sandbox backend (ADR-003)."""
    if settings.sandbox_backend == "e2b":
        if settings.e2b_api_key is None:
            raise AppError("SANDBOX_BACKEND=e2b requires E2B_API_KEY")
        return E2BSandbox(settings.e2b_api_key.get_secret_value(), settings.sandbox_timeout_s)
    return DockerSandbox(
        settings.sandbox_image, settings.sandbox_timeout_s, settings.sandbox_memory_mb
    )


def build_container(settings: Settings) -> Container:
    """Wire adapters and compile the graph. Opens no connections."""
    pool = make_pool(settings.database_url)
    checkpointer = AsyncPostgresSaver(pool, serde=make_serde())
    warehouse = AsyncpgWarehouse(settings.data_database_url)
    sandbox = build_sandbox(settings)
    deps = GraphDeps(
        llm=build_chat_model(settings, settings.planner_model),
        warehouse=warehouse,
        sandbox=sandbox,
        max_steps=settings.max_steps,
        approval_row_threshold=settings.approval_row_threshold,
        # ADR-002: code execution is always gated in prod, whatever the flag says.
        always_approve_code=settings.always_approve_code or settings.env == "prod",
        env=settings.env,
        max_rows=settings.max_rows,
        statement_timeout_ms=settings.statement_timeout_ms,
        sandbox_timeout_s=settings.sandbox_timeout_s,
    )
    return Container(
        settings=settings,
        pool=pool,
        checkpointer=checkpointer,
        runs=PostgresRunRepository(pool),
        warehouse=warehouse,
        sandbox=sandbox,
        deps=deps,
        graph=build_graph(deps, checkpointer),
    )
