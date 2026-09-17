"""In-memory LangGraph runs with a scripted LLM: routing, interrupts, budget, human edits."""

import uuid
from typing import Any

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from durable_analyst.domain.models import RunStatus
from durable_analyst.graph.build import build_graph
from durable_analyst.graph.deps import GraphDeps
from durable_analyst.graph.nodes.finalize import BUDGET_EXCEEDED
from durable_analyst.graph.serde import make_serde
from durable_analyst.graph.state import initial_state
from tests.fakes import FakeSandbox, FakeWarehouse, ScriptedLLM, tool_call

SQL = "select count(*) as n from orders"
HAPPY_PATH = [
    tool_call("describe_schema", {}, "c1"),
    tool_call("run_sql", {"sql": SQL}, "c2"),
    tool_call("final_answer", {"answer": "42 orders"}, "c3"),
]


def _graph(replies: list[Any], **overrides: Any) -> tuple[Any, FakeWarehouse, FakeSandbox]:
    warehouse = overrides.pop("warehouse", FakeWarehouse())
    sandbox = FakeSandbox()
    deps = GraphDeps(
        llm=ScriptedLLM(replies=replies),
        warehouse=warehouse,
        sandbox=sandbox,
        max_steps=overrides.pop("max_steps", 6),
        approval_row_threshold=overrides.pop("approval_row_threshold", 1_000),
        **overrides,
    )
    return build_graph(deps, MemorySaver(serde=make_serde())), warehouse, sandbox


def _cfg() -> dict[str, Any]:
    return {"configurable": {"thread_id": uuid.uuid4().hex}}


def _tools(result: dict[str, Any]) -> list[str]:
    return [c.tool for c in result["tool_calls"]]


@pytest.mark.asyncio
async def test_schema_then_sql_then_final_answer_completes_in_order() -> None:
    graph, warehouse, _ = _graph(HAPPY_PATH)
    result = await graph.ainvoke(initial_state("how many orders?"), _cfg())
    assert result["status"] is RunStatus.COMPLETED
    assert result["answer"] == "42 orders"
    assert _tools(result) == ["describe_schema", "run_sql", "final_answer"]
    assert result["step"] == 3
    assert "__interrupt__" not in result
    assert warehouse.executed == ["SELECT COUNT(*) AS n FROM orders"]


@pytest.mark.asyncio
async def test_large_scan_interrupts_and_resumes_on_approval() -> None:
    graph, warehouse, _ = _graph(HAPPY_PATH, warehouse=FakeWarehouse(estimated_rows=5_000))
    cfg = _cfg()
    paused = await graph.ainvoke(initial_state("q"), cfg)
    assert paused["__interrupt__"]
    request = paused["__interrupt__"][0].value
    assert request["kind"] == "sql"
    assert request["estimated_rows"] == 5_000
    assert paused["pending_approval"].kind == "sql"
    assert warehouse.executed == []
    snapshot = await graph.aget_state(cfg)
    assert snapshot.next == ("approval",)

    result = await graph.ainvoke(Command(resume={"approved": True}), cfg)
    assert result["status"] is RunStatus.COMPLETED
    assert _tools(result) == ["describe_schema", "run_sql", "final_answer"]
    assert warehouse.executed == ["SELECT COUNT(*) AS n FROM orders"]
    assert result["pending_approval"] is None


@pytest.mark.asyncio
async def test_rejection_cancels_the_run() -> None:
    graph, warehouse, _ = _graph(HAPPY_PATH, warehouse=FakeWarehouse(estimated_rows=5_000))
    cfg = _cfg()
    await graph.ainvoke(initial_state("q"), cfg)
    result = await graph.ainvoke(Command(resume={"approved": False, "reason": "too big"}), cfg)
    assert result["status"] is RunStatus.CANCELLED
    assert "too big" in result["answer"]
    assert _tools(result) == ["describe_schema", "human_reject"]
    assert warehouse.executed == []
    assert not (await graph.aget_state(cfg)).next


@pytest.mark.asyncio
async def test_edited_input_replaces_the_sql_and_is_recorded() -> None:
    graph, warehouse, _ = _graph(HAPPY_PATH, warehouse=FakeWarehouse(estimated_rows=5_000))
    cfg = _cfg()
    await graph.ainvoke(initial_state("q"), cfg)
    edited = "select count(*) as n from orders where status = 'delivered'"
    result = await graph.ainvoke(Command(resume={"approved": True, "edited_input": edited}), cfg)
    assert result["status"] is RunStatus.COMPLETED
    assert _tools(result) == ["describe_schema", "human_edit", "run_sql", "final_answer"]
    assert warehouse.executed == ["SELECT COUNT(*) AS n FROM orders WHERE status = 'delivered'"]
    ran = next(c for c in result["tool_calls"] if c.tool == "run_sql")
    assert "delivered" in ran.args["sql"]


@pytest.mark.asyncio
async def test_step_budget_exceeded_fails_with_reason() -> None:
    graph, _, _ = _graph([tool_call("describe_schema", {}, "loop")], max_steps=3)
    result = await graph.ainvoke(initial_state("q"), _cfg())
    assert result["status"] is RunStatus.FAILED
    assert result["answer"].startswith(BUDGET_EXCEEDED)
    assert result["step"] == 3
    assert _tools(result) == ["describe_schema", "describe_schema"]


@pytest.mark.asyncio
async def test_sql_guard_rejection_is_returned_to_the_model_not_raised() -> None:
    graph, warehouse, _ = _graph(
        [tool_call("run_sql", {"sql": "delete from orders"}, "c1"), HAPPY_PATH[2]]
    )
    result = await graph.ainvoke(initial_state("q"), _cfg())
    assert result["status"] is RunStatus.COMPLETED
    rejected = result["tool_calls"][0]
    assert rejected.tool == "run_sql"
    assert rejected.error and "only SELECT" in rejected.error
    assert warehouse.executed == []


@pytest.mark.asyncio
async def test_execute_code_gets_last_query_result_and_artifacts_are_kept() -> None:
    graph, _, sandbox = _graph(
        [
            tool_call("run_sql", {"sql": SQL}, "c1"),
            tool_call("execute_code", {"code": "print(1)"}, "c2"),
            HAPPY_PATH[2],
        ]
    )
    result = await graph.ainvoke(initial_state("q"), _cfg())
    assert result["status"] is RunStatus.COMPLETED
    assert sandbox.executed == ["print(1)"]
    assert '"columns": ["n"]' in sandbox.inputs[0]["data.json"]
    assert result["artifacts"] == {"out.txt": "aGk="}


@pytest.mark.asyncio
async def test_code_approval_is_forced_in_prod() -> None:
    graph, _, sandbox = _graph(
        [tool_call("execute_code", {"code": "print(1)"}, "c1"), HAPPY_PATH[2]], env="prod"
    )
    cfg = _cfg()
    paused = await graph.ainvoke(initial_state("q"), cfg)
    assert paused["__interrupt__"][0].value["kind"] == "code"
    assert sandbox.executed == []
    result = await graph.ainvoke(Command(resume={"approved": True}), cfg)
    assert result["status"] is RunStatus.COMPLETED
    assert sandbox.executed == ["print(1)"]


@pytest.mark.asyncio
async def test_plain_text_reply_without_tools_finalizes() -> None:
    from langchain_core.messages import AIMessage

    graph, _, _ = _graph([AIMessage(content="I cannot answer that.")])
    result = await graph.ainvoke(initial_state("q"), _cfg())
    assert result["status"] is RunStatus.COMPLETED
    assert result["answer"] == "I cannot answer that."
