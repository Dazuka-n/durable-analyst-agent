"""Terminal nodes: a final answer, or a failed run when the step budget is spent."""

from typing import Any

from langchain_core.messages import ToolMessage

from durable_analyst.core.metrics import AGENT_RUNS_TOTAL
from durable_analyst.domain.models import RunStatus, ToolCallRecord
from durable_analyst.graph.nodes.tools import last_tool_calls
from durable_analyst.graph.state import AnalystState, NodeFn
from durable_analyst.services.planner import FINAL_ANSWER

BUDGET_EXCEEDED = "BudgetExceeded"


def finalize(state: AnalystState) -> dict[str, Any]:
    """Lift the answer out of the ``final_answer`` call (or the plain text reply)."""
    messages = state["messages"]
    update: dict[str, Any] = {"status": RunStatus.COMPLETED}
    calls = [c for c in last_tool_calls(state) if c["name"] == FINAL_ANSWER]
    if calls:
        call = calls[0]
        answer = str(call["args"].get("answer", ""))
        update["tool_calls"] = [
            ToolCallRecord(step=state.get("step", 0), tool=FINAL_ANSWER, args=dict(call["args"]))
        ]
        # Close the tool call so the transcript stays valid for a later resume.
        update["messages"] = [ToolMessage(content="ok", tool_call_id=call["id"], name=FINAL_ANSWER)]
    else:
        answer = str(messages[-1].content) if messages else ""
    update["answer"] = answer
    AGENT_RUNS_TOTAL.labels(status=RunStatus.COMPLETED.value).inc()
    return update


def make_budget_exceeded_node(max_steps: int) -> NodeFn:
    """Fail the run with a reason the eval and the API can read."""

    def budget_exceeded(state: AnalystState) -> dict[str, Any]:
        AGENT_RUNS_TOTAL.labels(status=RunStatus.FAILED.value).inc()
        return {
            "status": RunStatus.FAILED,
            "answer": f"{BUDGET_EXCEEDED}: {max_steps} steps used without a final answer",
        }

    return budget_exceeded
