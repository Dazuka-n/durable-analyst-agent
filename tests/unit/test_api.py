"""HTTP surface with a stubbed container: in-memory graph, scripted LLM, dict repository."""

import asyncio
from collections.abc import AsyncIterator

import httpx
import pytest
from langgraph.checkpoint.memory import MemorySaver

from durable_analyst.api.app import create_app
from durable_analyst.graph.build import build_graph
from durable_analyst.graph.deps import GraphDeps
from durable_analyst.graph.runner import RunDriver
from durable_analyst.graph.serde import make_serde
from tests.fakes import FakeSandbox, FakeWarehouse, MemoryRunRepository, ScriptedLLM, tool_call

REPLIES = [
    tool_call("describe_schema", {}, "c1"),
    tool_call("run_sql", {"sql": "select count(*) as n from orders"}, "c2"),
    tool_call("final_answer", {"answer": "42"}, "c3"),
]


@pytest.fixture
def repo() -> MemoryRunRepository:
    return MemoryRunRepository()


@pytest.fixture
def warehouse() -> FakeWarehouse:
    return FakeWarehouse(estimated_rows=10)


@pytest.fixture
async def client(
    repo: MemoryRunRepository, warehouse: FakeWarehouse
) -> AsyncIterator[httpx.AsyncClient]:
    deps = GraphDeps(
        llm=ScriptedLLM(replies=REPLIES),
        warehouse=warehouse,
        sandbox=FakeSandbox(),
        approval_row_threshold=1_000,
    )
    app = create_app(lifespan=False)
    driver = RunDriver(build_graph(deps, MemorySaver(serde=make_serde())), repo)
    app.state.driver = driver
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    await driver.close()


async def _wait_for(client: httpx.AsyncClient, thread_id: str, statuses: set[str]) -> dict:
    for _ in range(100):
        body = (await client.get(f"/runs/{thread_id}")).json()
        if body["status"] in statuses:
            return body
        await asyncio.sleep(0.01)
    raise AssertionError(f"run {thread_id} never reached {statuses}: {body}")


@pytest.mark.asyncio
async def test_post_run_returns_thread_id_and_completes(client: httpx.AsyncClient) -> None:
    resp = await client.post("/runs", json={"question": "how many orders?"})
    assert resp.status_code == 202
    body = resp.json()
    assert body["thread_id"] == body["id"]
    assert body["status"] == "running"
    assert "X-Request-ID" in resp.headers

    done = await _wait_for(client, body["thread_id"], {"completed", "failed"})
    assert done["status"] == "completed"
    assert done["answer"] == "42"
    assert [h["tool"] for h in done["history"]] == ["describe_schema", "run_sql", "final_answer"]
    assert done["pending_approval"] is None

    history = await client.get(f"/runs/{body['thread_id']}/history")
    assert history.status_code == 200
    assert len(history.json()) >= 4
    assert history.json()[0]["tool_calls"] == ["describe_schema", "run_sql", "final_answer"]


@pytest.mark.asyncio
async def test_unknown_run_is_404(client: httpx.AsyncClient) -> None:
    resp = await client.get("/runs/nope")
    assert resp.status_code == 404
    assert resp.json()["type"] == "NotFoundError"
    assert (await client.get("/runs/nope/history")).status_code == 404
    assert (await client.get("/runs/nope/artifacts/x.png")).status_code == 404


@pytest.mark.asyncio
async def test_approve_on_non_waiting_run_is_409(client: httpx.AsyncClient) -> None:
    thread_id = (await client.post("/runs", json={"question": "q"})).json()["thread_id"]
    await _wait_for(client, thread_id, {"completed"})
    resp = await client.post(f"/runs/{thread_id}/approve", json={"approved": True})
    assert resp.status_code == 409
    assert resp.json()["type"] == "ApprovalRequiredError"
    assert (await client.post(f"/runs/{thread_id}/resume")).status_code == 409


@pytest.mark.asyncio
async def test_waiting_run_exposes_pending_approval_and_resumes(
    client: httpx.AsyncClient, warehouse: FakeWarehouse
) -> None:
    warehouse.estimated_rows = 1_000_000
    thread_id = (await client.post("/runs", json={"question": "q"})).json()["thread_id"]
    waiting = await _wait_for(client, thread_id, {"waiting_approval"})
    assert waiting["pending_approval"]["kind"] == "sql"
    assert waiting["pending_approval"]["estimated_rows"] == 1_000_000

    resp = await client.post(
        f"/runs/{thread_id}/approve", json={"approved": True, "reason": "fine"}
    )
    assert resp.status_code == 202
    done = await _wait_for(client, thread_id, {"completed", "failed"})
    assert done["status"] == "completed"
    assert done["answer"] == "42"


@pytest.mark.asyncio
async def test_validation_health_and_metrics(client: httpx.AsyncClient) -> None:
    assert (await client.post("/runs", json={"question": ""})).status_code == 422
    assert (await client.get("/healthz")).json() == {"status": "ok"}
    metrics = await client.get("/metrics")
    assert metrics.status_code == 200
    assert b"agent_steps_total" in metrics.content
