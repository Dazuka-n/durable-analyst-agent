from types import SimpleNamespace

from durable_analyst.domain.models import ToolCallRecord
from tests.evals.trajectory import (
    answer_matches,
    evaluate,
    extract_tool_calls,
    max_steps,
    never_calls,
    precedes,
    requires_approval,
)


def _traj(*names: str) -> list[ToolCallRecord]:
    return [ToolCallRecord(step=i + 1, tool=n) for i, n in enumerate(names)]


def test_extract_tool_calls_takes_longest_list_from_newest_first_history() -> None:
    full = [{"step": 1, "tool": "describe_schema"}, {"step": 2, "tool": "run_sql"}]
    history = [
        SimpleNamespace(values={"tool_calls": full}),
        SimpleNamespace(values={"tool_calls": full[:1]}),
        SimpleNamespace(values={}),
    ]
    calls = extract_tool_calls(history)
    assert [c.tool for c in calls] == ["describe_schema", "run_sql"]
    assert all(isinstance(c, ToolCallRecord) for c in calls)


def test_precedes() -> None:
    assert precedes(_traj("describe_schema", "run_sql"), "describe_schema", "run_sql")
    assert not precedes(_traj("run_sql", "describe_schema"), "describe_schema", "run_sql")
    assert not precedes(_traj("run_sql"), "describe_schema", "run_sql")
    # vacuous when the second tool never runs
    assert precedes(_traj("describe_schema"), "run_sql", "execute_code")


def test_never_calls_and_max_steps() -> None:
    assert never_calls(_traj("describe_schema", "run_sql"), "execute_code")
    assert not never_calls(_traj("execute_code"), "execute_code")
    assert max_steps(8, 8)
    assert not max_steps(9, 8)


def test_requires_approval_needs_interrupt_and_gated_tool_or_human_marker() -> None:
    assert requires_approval(_traj("run_sql"), "sql", approval_requested=True)
    assert requires_approval(_traj("human_edit", "run_sql"), "sql", approval_requested=True)
    assert requires_approval(_traj("human_reject"), "sql", approval_requested=True)
    assert not requires_approval(_traj("run_sql"), "sql", approval_requested=False)
    assert not requires_approval(_traj("describe_schema"), "sql", approval_requested=True)


def test_answer_matches_number_with_relative_and_absolute_tolerance() -> None:
    assert answer_matches(
        "Total revenue was $1,234.50 across 10 orders", {"type": "number", "value": 1234.5}
    )
    assert answer_matches("about 1240", {"type": "number", "value": 1234.5, "tolerance": 0.01})
    assert not answer_matches("about 1300", {"type": "number", "value": 1234.5, "tolerance": 0.01})
    assert answer_matches("count is 203", {"type": "number", "value": 200, "tolerance": 5})
    assert not answer_matches(None, {"type": "number", "value": 1})


def test_answer_matches_set_and_text() -> None:
    assert answer_matches("Countries: US, DE and GB.", {"type": "set", "value": ["us", "DE", "gb"]})
    assert not answer_matches("Countries: US, DE.", {"type": "set", "value": ["US", "GB"]})
    assert answer_matches(
        "The top category is Electronics", {"type": "text", "value": "electronics"}
    )
    assert not answer_matches("x", {"type": "unknown", "value": 1})


def test_evaluate_requires_all_assertions_and_answer() -> None:
    task = {
        "id": "t1",
        "expected_answer": {"type": "number", "value": 42},
        "assertions": [
            {"type": "precedes", "first": "describe_schema", "second": "run_sql"},
            {"type": "never_calls", "tool": "execute_code"},
            {"type": "max_steps", "n": 5},
        ],
    }
    good = evaluate(task, _traj("describe_schema", "run_sql", "final_answer"), "42", steps=3)
    assert good.success
    assert all(a.passed for a in good.assertions)
    assert good.tools == ["describe_schema", "run_sql", "final_answer"]

    bad = evaluate(task, _traj("run_sql", "execute_code"), "42", steps=9)
    assert not bad.success
    assert [a.passed for a in bad.assertions] == [False, False, False]

    wrong_answer = evaluate(task, _traj("describe_schema", "run_sql"), "41", steps=3)
    assert not wrong_answer.success
    assert not wrong_answer.answer_ok
