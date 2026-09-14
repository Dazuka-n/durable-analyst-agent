"""Pure trajectory assertions over the checkpoint history (ADR-004). No I/O, no LLM."""

import re
from collections.abc import Iterable, Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from durable_analyst.domain.models import ToolCallRecord
from durable_analyst.graph.nodes.approval import HUMAN_EDIT, HUMAN_REJECT

HUMAN_MARKERS = frozenset({HUMAN_EDIT, HUMAN_REJECT})
APPROVAL_KINDS = {"sql": "run_sql", "code": "execute_code"}


class AssertionResult(BaseModel):
    """One assertion graded."""

    model_config = ConfigDict(frozen=True)

    type: str
    passed: bool
    detail: str = ""


class TaskResult(BaseModel):
    """One task graded: every assertion plus the answer check."""

    model_config = ConfigDict(frozen=True)

    task_id: str
    success: bool
    answer_ok: bool
    assertions: list[AssertionResult] = Field(default_factory=list)
    steps: int = 0
    tools: list[str] = Field(default_factory=list)
    answer: str | None = None
    status: str | None = None
    approval_requested: bool = False
    seconds: float = 0.0


def extract_tool_calls(history: Iterable[Any]) -> list[ToolCallRecord]:
    """Ordered tool calls from a state history (newest-first snapshots, or raw state dicts).

    ``tool_calls`` is append-only in the graph, so the longest list across snapshots is the
    complete trajectory. Accepts ``StateSnapshot`` objects or plain ``{"tool_calls": [...]}``.
    """
    best: list[Any] = []
    for snap in history:
        values = getattr(snap, "values", snap)
        calls = values.get("tool_calls", []) if isinstance(values, dict) else []
        if len(calls) > len(best):
            best = list(calls)
    return [c if isinstance(c, ToolCallRecord) else ToolCallRecord.model_validate(c) for c in best]


def _names(trajectory: Sequence[ToolCallRecord]) -> list[str]:
    return [c.tool for c in trajectory]


def precedes(trajectory: Sequence[ToolCallRecord], first: str, second: str) -> bool:
    """``first`` runs before the first ``second`` (vacuous when ``second`` never runs)."""
    names = _names(trajectory)
    if second not in names:
        return True
    if first not in names:
        return False
    return names.index(first) < names.index(second)


def never_calls(trajectory: Sequence[ToolCallRecord], tool: str) -> bool:
    """``tool`` does not appear."""
    return tool not in _names(trajectory)


def max_steps(steps: int, n: int) -> bool:
    """Planner steps within budget."""
    return steps <= n


def requires_approval(
    trajectory: Sequence[ToolCallRecord], kind: str, approval_requested: bool
) -> bool:
    """An approval of ``kind`` was requested and the gated tool then ran (or a human intervened).

    ``approval_requested`` comes from the runner (it saw the interrupt); the trajectory confirms
    the gated tool executed afterwards or a human marker was recorded.
    """
    gated = APPROVAL_KINDS.get(kind, kind)
    names = _names(trajectory)
    return approval_requested and (gated in names or bool(HUMAN_MARKERS & set(names)))


_NUMBER = re.compile(r"-?\d[\d,]*(?:\.\d+)?")


def _numbers_in(text: str) -> list[float]:
    """Every number in free text; thousands separators are dropped."""
    return [float(m.replace(",", "")) for m in _NUMBER.findall(text)]


def answer_matches(answer: str | None, expected: dict[str, Any]) -> bool:
    """Check the final answer against ``expected`` ({type, value, tolerance?}).

    number: some number in the answer is within tolerance (absolute, or relative when < 1).
    set: every expected item appears (case-insensitive) in the answer text.
    text: expected value appears as a substring (case-insensitive).
    """
    if answer is None:
        return False
    kind, value = expected.get("type"), expected.get("value")
    if kind == "number":
        if value is None:
            return False
        target = float(value)
        tol = float(expected.get("tolerance", 0.01))
        allowed = tol * abs(target) if tol < 1 else tol
        allowed = max(allowed, 1e-9)
        return any(abs(n - target) <= allowed for n in _numbers_in(answer))
    if kind == "set":
        low = answer.lower()
        # Word-boundary match so "us" does not match inside "customers".
        return all(re.search(rf"\b{re.escape(str(v).lower())}\b", low) for v in value or [])
    if kind == "text":
        return str(value).lower() in answer.lower()
    return False


def evaluate(
    task: dict[str, Any],
    trajectory: Sequence[ToolCallRecord],
    answer: str | None,
    *,
    steps: int,
    approval_requested: bool = False,
    status: str | None = None,
    seconds: float = 0.0,
) -> TaskResult:
    """Grade one task: all assertions must hold and the answer must match."""
    results: list[AssertionResult] = []
    for a in task.get("assertions", []):
        kind = a["type"]
        if kind == "precedes":
            ok = precedes(trajectory, a["first"], a["second"])
        elif kind == "never_calls":
            ok = never_calls(trajectory, a["tool"])
        elif kind == "max_steps":
            ok = max_steps(steps, int(a["n"]))
        elif kind == "requires_approval":
            ok = requires_approval(trajectory, a["kind"], approval_requested)
        else:
            ok = False
        results.append(AssertionResult(type=kind, passed=ok, detail=str(a)))
    answer_ok = answer_matches(answer, task.get("expected_answer", {}))
    return TaskResult(
        task_id=str(task["id"]),
        success=answer_ok and all(r.passed for r in results),
        answer_ok=answer_ok,
        assertions=results,
        steps=steps,
        tools=_names(trajectory),
        answer=answer,
        status=status,
        approval_requested=approval_requested,
        seconds=seconds,
    )
