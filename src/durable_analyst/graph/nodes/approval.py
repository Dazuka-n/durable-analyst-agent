"""Approval node: pause the graph until a human decides (ADR-002).

``interrupt()`` checkpoints and raises; on ``Command(resume=decision)`` LangGraph re-runs this
node from the top and ``interrupt()`` returns the decision instead of raising.
"""

from typing import Any

from langgraph.types import interrupt

from durable_analyst.domain.models import ApprovalDecision, RunStatus, ToolCallRecord
from durable_analyst.graph.state import AnalystState

HUMAN_EDIT = "human_edit"
HUMAN_REJECT = "human_reject"


def approval(state: AnalystState) -> dict[str, Any]:
    """Interrupt with the pending request; apply the decision when resumed."""
    request = state.get("pending_approval")
    if request is None:  # pragma: no cover - router guarantees this
        return {}
    raw = interrupt(request.model_dump())
    decision = ApprovalDecision.model_validate(raw)
    step = state.get("step", 0)
    if not decision.approved:
        return {
            "approval_decision": decision,
            "pending_approval": None,
            "status": RunStatus.CANCELLED,
            "answer": f"Rejected by human: {decision.reason or 'no reason given'}",
            "tool_calls": [
                ToolCallRecord(
                    step=step,
                    tool=HUMAN_REJECT,
                    args={"kind": request.kind, "reason": decision.reason},
                    result_preview=request.proposal,
                )
            ],
        }
    records: list[ToolCallRecord] = []
    if decision.edited_input and decision.edited_input != request.proposal:
        # Recorded so the trajectory eval can see that a human intervened (ADR-002).
        records.append(
            ToolCallRecord(
                step=step,
                tool=HUMAN_EDIT,
                args={"kind": request.kind, "original": request.proposal},
                result_preview=decision.edited_input,
            )
        )
    return {"approval_decision": decision, "pending_approval": None, "tool_calls": records}
