"""Real AsyncPostgresSaver: interrupt, throw the graph away, rebuild from the DSN, resume."""

import uuid
from collections.abc import AsyncIterator, Iterator

import pytest
from langgraph.types import Command

from durable_analyst.adapters.db import make_pool
from durable_analyst.adapters.migrate import migrate
from durable_analyst.domain.models import RunStatus
from durable_analyst.graph.build import build_graph
from durable_analyst.graph.deps import GraphDeps
from durable_analyst.graph.serde import make_serde
from durable_analyst.graph.state import initial_state
from tests.fakes import FakeSandbox, FakeWarehouse, ScriptedLLM, tool_call

pytestmark = pytest.mark.integration

REPLIES = [
    tool_call("describe_schema", {}, "c1"),
    tool_call("run_sql", {"sql": "select count(*) as n from orders"}, "c2"),
    tool_call("final_answer", {"answer": "42"}, "c3"),
]


@pytest.fixture(scope="module")
def dsn() -> Iterator[str]:
    try:
        from testcontainers.postgres import PostgresContainer
    except ImportError:  # pragma: no cover
        pytest.skip("testcontainers not installed")
    try:
        container = PostgresContainer("postgres:16-alpine", driver=None)
        container.start()
    except Exception as exc:  # docker not available
        pytest.skip(f"docker unavailable: {exc}")
    try:
        yield container.get_connection_url()
    finally:
        container.stop()


@pytest.fixture
async def migrated(dsn: str) -> AsyncIterator[str]:
    await migrate(dsn)
    await migrate(dsn)  # idempotent: second run applies nothing and setup() is a no-op
    yield dsn


async def _build(dsn: str, warehouse: FakeWarehouse):
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    pool = make_pool(dsn, max_size=2)
    await pool.open()
    checkpointer = AsyncPostgresSaver(pool, serde=make_serde())
    deps = GraphDeps(
        llm=ScriptedLLM(replies=REPLIES),
        warehouse=warehouse,
        sandbox=FakeSandbox(),
        approval_row_threshold=1_000,
    )
    return build_graph(deps, checkpointer), pool


@pytest.mark.asyncio
async def test_interrupted_run_resumes_from_a_fresh_graph_instance(migrated: str) -> None:
    cfg = {"configurable": {"thread_id": uuid.uuid4().hex}}
    warehouse = FakeWarehouse(estimated_rows=5_000)

    graph, pool = await _build(migrated, warehouse)
    paused = await graph.ainvoke(initial_state("how many orders?"), cfg)
    assert paused["__interrupt__"][0].value["kind"] == "sql"
    await pool.close()
    del graph  # simulate the process dying while waiting for approval (ADR-001/002)

    warehouse2 = FakeWarehouse(estimated_rows=5_000)
    graph2, pool2 = await _build(migrated, warehouse2)
    try:
        snapshot = await graph2.aget_state(cfg)
        assert snapshot.next == ("approval",)
        assert snapshot.values["pending_approval"].kind == "sql"

        result = await graph2.ainvoke(Command(resume={"approved": True}), cfg)
        assert result["status"] is RunStatus.COMPLETED
        assert result["answer"] == "42"
        assert [c.tool for c in result["tool_calls"]] == [
            "describe_schema",
            "run_sql",
            "final_answer",
        ]
        assert warehouse2.executed == ["SELECT COUNT(*) AS n FROM orders"]

        history = [s async for s in graph2.aget_state_history(cfg)]
        assert len(history) >= 6
        assert history[0].values["tool_calls"][-1].tool == "final_answer"
    finally:
        await pool2.close()
