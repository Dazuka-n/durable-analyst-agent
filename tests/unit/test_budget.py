from durable_analyst.services.budget import StepBudget, should_stop


def test_remaining_counts_down_and_floors_at_zero() -> None:
    budget = StepBudget(3)
    assert budget.remaining(0) == 3
    assert budget.remaining(2) == 1
    assert budget.remaining(7) == 0


def test_exhausted_exactly_at_max() -> None:
    budget = StepBudget(3)
    assert not budget.is_exhausted(2)
    assert budget.is_exhausted(3)
    assert budget.is_exhausted(4)


def test_should_stop_reads_step_from_state() -> None:
    assert not should_stop({"step": 1}, max_steps=2)
    assert should_stop({"step": 2}, max_steps=2)
    assert not should_stop({}, max_steps=1)
