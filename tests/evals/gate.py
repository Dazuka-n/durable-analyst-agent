"""Pure CI gate: fail when task success drops more than ``max_drop`` below the baseline."""

from typing import Any

METRIC = "task_success_rate"


def gate(summary: dict[str, Any], baseline: dict[str, Any], max_drop: float) -> tuple[bool, str]:
    """Compare ``summary[METRIC]`` to ``baseline[METRIC]``.

    Returns:
        ``(passed, message)``; the message is printed by the runner.
    """
    current = float(summary.get(METRIC, 0.0))
    base = float(baseline.get(METRIC, 0.0))
    drop = base - current
    passed = drop <= max_drop
    verdict = "PASS" if passed else "FAIL"
    return passed, (
        f"gate {verdict}: {METRIC} {current:.3f} vs baseline {base:.3f} "
        f"(drop {drop:+.3f}, allowed {max_drop:.3f})"
    )
