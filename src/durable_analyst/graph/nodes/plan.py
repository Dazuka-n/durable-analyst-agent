"""Planner node: one LLM call with the analyst tools bound; one call is one step."""

from typing import Any

from langchain_core.messages import AIMessage, SystemMessage

from durable_analyst.core.metrics import AGENT_STEPS_TOTAL
from durable_analyst.graph.deps import GraphDeps
from durable_analyst.graph.state import AnalystState, NodeFn
from durable_analyst.services.planner import TOOLS, build_system_prompt


def make_plan_node(deps: GraphDeps) -> NodeFn:
    """Bind tools once; the system prompt is rebuilt per step so the budget line is current."""
    llm = deps.llm.bind_tools(TOOLS)

    async def plan(state: AnalystState) -> dict[str, Any]:
        step = state.get("step", 0)
        system = SystemMessage(content=build_system_prompt(step, deps.max_steps))
        reply = await llm.ainvoke([system, *state["messages"]])
        if not isinstance(reply, AIMessage):  # pragma: no cover - defensive
            reply = AIMessage(content=str(reply))
        AGENT_STEPS_TOTAL.inc()
        return {"messages": [reply], "step": step + 1}

    return plan
