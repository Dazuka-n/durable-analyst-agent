"""Tool node: executes the planner's tool call against the ports and records the trajectory.

Approval gating lives here, not in the router, because deciding whether ``run_sql`` needs a
human requires an ``EXPLAIN`` round-trip (ADR-002). When a gate is hit the node returns a
``pending_approval`` and the graph routes to the approval node; after the decision the graph
comes back here and the same tool call runs with ``approval_decision`` set.
"""

import json
import time
from typing import Any

from langchain_core.messages import AIMessage, ToolCall, ToolMessage

from durable_analyst.core.logging import get_logger
from durable_analyst.core.metrics import AGENT_SANDBOX_RUNS_TOTAL, AGENT_TOOL_LATENCY
from durable_analyst.domain.models import ApprovalRequest, QueryResult, ToolCallRecord
from durable_analyst.graph.deps import GraphDeps
from durable_analyst.graph.state import AnalystState, NodeFn
from durable_analyst.services.approval import needs_code_approval, needs_sql_approval
from durable_analyst.services.planner import DATA_FILE, DESCRIBE_SCHEMA, EXECUTE_CODE, RUN_SQL
from durable_analyst.services.sql_guard import guard_select

log = get_logger(__name__)

PREVIEW_CHARS = 4_000
PREVIEW_ROWS = 50
ONE_TOOL_PER_TURN = "ignored: call one tool per turn; re-issue this call next turn if still needed"


def last_tool_calls(state: AnalystState) -> list[ToolCall]:
    """Tool calls of the most recent AI message (empty when the planner replied with text)."""
    messages = state.get("messages", [])
    if not messages or not isinstance(messages[-1], AIMessage):
        return []
    return list(messages[-1].tool_calls)


def _preview(text: str) -> str:
    return text if len(text) <= PREVIEW_CHARS else text[:PREVIEW_CHARS] + "\n...[truncated]"


def _query_result_text(qr: QueryResult) -> str:
    body = {
        "columns": qr.columns,
        "rows": qr.rows[:PREVIEW_ROWS],
        "row_count": qr.row_count,
        "truncated": qr.truncated or qr.row_count > PREVIEW_ROWS,
    }
    return json.dumps(body, default=str)


def make_tools_node(deps: GraphDeps) -> NodeFn:
    """Build the node closure over the injected ports."""

    async def run_sql(state: AnalystState, args: dict[str, Any]) -> dict[str, Any]:
        verdict = guard_select(str(args.get("sql", "")))
        if not verdict.ok or verdict.normalized_sql is None:
            return {"error": f"sql rejected: {verdict.reason}"}
        sql = verdict.normalized_sql
        decision = state.get("approval_decision")
        if decision is None:
            estimated = await deps.warehouse.estimate_rows(sql)
            if needs_sql_approval(estimated, deps.approval_row_threshold):
                return {
                    "pending_approval": ApprovalRequest(
                        kind="sql",
                        proposal=sql,
                        reason=f"estimated scan of {estimated} rows >= "
                        f"{deps.approval_row_threshold}",
                        estimated_rows=estimated,
                    )
                }
        elif decision.edited_input:
            edited = guard_select(decision.edited_input)
            if not edited.ok or edited.normalized_sql is None:
                return {"error": f"edited sql rejected: {edited.reason}"}
            sql = edited.normalized_sql
        qr = await deps.warehouse.run_select(sql, deps.max_rows, deps.statement_timeout_ms)
        return {"text": _query_result_text(qr), "last_query_result": qr, "args": {"sql": sql}}

    async def execute_code(state: AnalystState, args: dict[str, Any]) -> dict[str, Any]:
        code = str(args.get("code", ""))
        decision = state.get("approval_decision")
        if decision is None and needs_code_approval(deps.env, deps.always_approve_code):
            return {
                "pending_approval": ApprovalRequest(
                    kind="code", proposal=code, reason="code execution requires approval"
                )
            }
        if decision is not None and decision.edited_input:
            code = decision.edited_input
        inputs: dict[str, str] = {}
        qr = state.get("last_query_result")
        if qr is not None:
            inputs[DATA_FILE] = json.dumps({"columns": qr.columns, "rows": qr.rows}, default=str)
        result = await deps.sandbox.run(code, inputs, deps.sandbox_timeout_s)
        outcome = "timeout" if result.timed_out else ("ok" if result.exit_code == 0 else "error")
        AGENT_SANDBOX_RUNS_TOTAL.labels(outcome=outcome).inc()
        text = json.dumps(
            {
                "exit_code": result.exit_code,
                "timed_out": result.timed_out,
                "stdout": _preview(result.stdout),
                "stderr": _preview(result.stderr),
                "artifacts": sorted(result.artifacts),
            }
        )
        return {"text": text, "artifacts": result.artifacts, "args": {"code": code}}

    async def dispatch(state: AnalystState, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == DESCRIBE_SCHEMA:
            return {"text": (await deps.warehouse.describe_schema()).text}
        if name == RUN_SQL:
            return await run_sql(state, args)
        if name == EXECUTE_CODE:
            return await execute_code(state, args)
        return {"error": f"unknown tool: {name}"}

    async def tools(state: AnalystState) -> dict[str, Any]:
        calls = last_tool_calls(state)
        if not calls:
            return {}
        call, *extra = calls
        name, args = call["name"], dict(call["args"])
        t0 = time.perf_counter()
        try:
            outcome = await dispatch(state, name, args)
        except Exception as exc:
            log.warning("tool_failed", tool=name, error=str(exc))
            outcome = {"error": f"{type(exc).__name__}: {exc}"}
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        AGENT_TOOL_LATENCY.labels(tool=name).observe(elapsed_ms / 1000)

        if "pending_approval" in outcome:
            # Nothing executed yet; the approval node takes over and routes back here.
            return {"pending_approval": outcome["pending_approval"]}

        error = outcome.get("error")
        text = error or outcome["text"]
        record = ToolCallRecord(
            step=state.get("step", 0),
            tool=name,
            args=outcome.get("args", args),
            result_preview=_preview(text),
            elapsed_ms=elapsed_ms,
            error=error,
        )
        messages = [ToolMessage(content=text, tool_call_id=call["id"], name=name)]
        messages += [
            ToolMessage(content=ONE_TOOL_PER_TURN, tool_call_id=c["id"], name=c["name"])
            for c in extra
        ]
        update: dict[str, Any] = {
            "messages": messages,
            "tool_calls": [record],
            "pending_approval": None,
            "approval_decision": None,
        }
        if "last_query_result" in outcome:
            update["last_query_result"] = outcome["last_query_result"]
        if outcome.get("artifacts"):
            update["artifacts"] = outcome["artifacts"]
        return update

    return tools
