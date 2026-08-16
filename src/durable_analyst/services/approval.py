"""Pure approval policy (ADR-002) and the EXPLAIN-plan reader that feeds it."""

from collections.abc import Mapping
from typing import Any


def needs_sql_approval(estimated_rows: int | None, threshold: int) -> bool:
    """A scan at or above ``threshold`` rows needs a human. Unknown estimates do not."""
    return estimated_rows is not None and estimated_rows >= threshold


def needs_code_approval(env: str, always: bool) -> bool:
    """Code execution is always gated in prod, or when the operator says so."""
    return always or env == "prod"


def plan_rows_scanned(plan: Mapping[str, Any]) -> int:
    """Largest ``Plan Rows`` in an ``EXPLAIN (FORMAT JSON)`` tree.

    The root estimate is the *output* size; an aggregate over a billion rows outputs one.
    The widest node is the better proxy for what the query will touch (ADR-002).
    """
    best = int(plan.get("Plan Rows", 0))
    for child in plan.get("Plans", []):
        best = max(best, plan_rows_scanned(child))
    return best
