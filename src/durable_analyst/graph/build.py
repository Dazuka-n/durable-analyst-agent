"""Wire the analyst graph (ADR-001).

    plan -> tools | finalize | budget_exceeded
    tools -> approval | plan
    approval -> tools | END   (rejected runs end as cancelled)

Approval is reached from ``tools`` rather than ``plan`` because the SQL gate needs an
``EXPLAIN`` round-trip (see ``nodes/tools.py``). Interrupts come from ``interrupt()`` inside the
approval node, not from ``interrupt_before`` (ADR-002).
"""

from typing import Any, Final

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from durable_analyst.graph.deps import GraphDeps
from durable_analyst.graph.nodes.approval import approval
from durable_analyst.graph.nodes.finalize import finalize, make_budget_exceeded_node
from durable_analyst.graph.nodes.plan import make_plan_node
from durable_analyst.graph.nodes.tools import last_tool_calls, make_tools_node
from durable_analyst.graph.state import AnalystState
from durable_analyst.services.budget import should_stop
from durable_analyst.services.planner import FINAL_ANSWER

PLAN: Final = "plan"
TOOLS: Final = "tools"
APPROVAL: Final = "approval"
FINALIZE: Final = "finalize"
BUDGET_EXCEEDED: Final = "budget_exceeded"


def build_graph(
    deps: GraphDeps, checkpointer: BaseCheckpointSaver[Any] | None
) -> CompiledStateGraph[AnalystState, None, AnalystState, AnalystState]:
    """Compile the graph against the given ports and checkpointer.

    Args:
        deps: Ports and settings the nodes read.
        checkpointer: ``AsyncPostgresSaver`` in production, ``MemorySaver`` in unit tests.
    """

    def route_after_plan(state: AnalystState) -> str:
        calls = last_tool_calls(state)
        if not calls or any(c["name"] == FINAL_ANSWER for c in calls):
            return FINALIZE
        if should_stop(state, deps.max_steps):
            return BUDGET_EXCEEDED
        return TOOLS

    def route_after_tools(state: AnalystState) -> str:
        return APPROVAL if state.get("pending_approval") is not None else PLAN

    def route_after_approval(state: AnalystState) -> str:
        decision = state.get("approval_decision")
        return TOOLS if decision is not None and decision.approved else END

    graph: StateGraph[AnalystState, None, AnalystState, AnalystState] = StateGraph(AnalystState)
    graph.add_node(PLAN, make_plan_node(deps))
    graph.add_node(TOOLS, make_tools_node(deps))
    graph.add_node(APPROVAL, approval)
    graph.add_node(FINALIZE, finalize)
    graph.add_node(BUDGET_EXCEEDED, make_budget_exceeded_node(deps.max_steps))
    graph.add_edge(START, PLAN)
    graph.add_conditional_edges(PLAN, route_after_plan)
    graph.add_conditional_edges(TOOLS, route_after_tools)
    graph.add_conditional_edges(APPROVAL, route_after_approval)
    graph.add_edge(FINALIZE, END)
    graph.add_edge(BUDGET_EXCEEDED, END)
    return graph.compile(checkpointer=checkpointer)
