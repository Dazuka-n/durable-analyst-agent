from tests.evals.gate import gate


def test_gate_passes_within_allowed_drop() -> None:
    ok, msg = gate({"task_success_rate": 0.77}, {"task_success_rate": 0.8}, max_drop=0.05)
    assert ok
    assert "PASS" in msg


def test_gate_fails_beyond_allowed_drop() -> None:
    ok, msg = gate({"task_success_rate": 0.70}, {"task_success_rate": 0.8}, max_drop=0.05)
    assert not ok
    assert "FAIL" in msg


def test_gate_improvement_always_passes() -> None:
    ok, _ = gate({"task_success_rate": 0.95}, {"task_success_rate": 0.8}, max_drop=0.0)
    assert ok
