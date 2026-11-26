"""Graph state. Everything here is checkpointed after every super-step (ADR-001)."""

import operator
from typing import Annotated, Any, Protocol, TypedDict

from langchain_core.messages import AnyMessage, HumanMessage
from langgraph.graph.message import add_messages

from durable_analyst.domain.models import (
    ApprovalDecision,
    ApprovalRequest,
    QueryResult,
    RunStatus,
    ToolCallRecord,
)


def merge_dicts(left: dict[str, str], right: dict[str, str]) -> dict[str, str]:
    """Reducer: later artifacts with the same name win."""
    return {**left, **right}


class AnalystState(TypedDict, total=False):
    """One run. ``tool_calls`` is append-only so the eval can grade the whole path (ADR-004)."""

    messages: Annotated[list[AnyMessage], add_messages]
    question: str
    step: int
    tool_calls: Annotated[list[ToolCallRecord], operator.add]
    pending_approval: ApprovalRequest | None
    approval_decision: ApprovalDecision | None  # set by the approval node, consumed by tools
    last_query_result: QueryResult | None
    artifacts: Annotated[dict[str, str], merge_dicts]
    answer: str | None
    status: RunStatus


class NodeFn(Protocol):
    """Shape LangGraph's ``add_node`` accepts (sync or async)."""

    def __call__(self, state: AnalystState) -> Any:
        """Return a partial state update."""


def initial_state(question: str) -> AnalystState:
    """Input for a fresh thread."""
    return AnalystState(
        messages=[HumanMessage(content=question)],
        question=question,
        step=0,
        tool_calls=[],
        pending_approval=None,
        approval_decision=None,
        last_query_result=None,
        artifacts={},
        answer=None,
        status=RunStatus.RUNNING,
    )
