"""Step budget: one planner (LLM) call is one step."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class StepBudget:
    """Hard cap on planner steps for one run."""

    max_steps: int

    def remaining(self, step: int) -> int:
        """Steps left after ``step`` have been taken (never negative)."""
        return max(self.max_steps - step, 0)

    def is_exhausted(self, step: int) -> bool:
        """True once ``step`` planner calls have been spent."""
        return step >= self.max_steps


def should_stop(state: Mapping[str, Any], max_steps: int) -> bool:
    """True when the run has spent its whole budget (the graph then fails the run)."""
    return StepBudget(max_steps).is_exhausted(int(state.get("step", 0)))
