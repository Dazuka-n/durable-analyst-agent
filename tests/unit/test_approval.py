from durable_analyst.services.approval import (
    needs_code_approval,
    needs_sql_approval,
    plan_rows_scanned,
)


def test_sql_approval_at_or_above_threshold_only() -> None:
    assert needs_sql_approval(100_000, 100_000)
    assert needs_sql_approval(1_000_000, 100_000)
    assert not needs_sql_approval(99_999, 100_000)
    assert not needs_sql_approval(None, 100_000)


def test_code_approval_forced_in_prod_or_when_flagged() -> None:
    assert needs_code_approval("prod", always=False)
    assert needs_code_approval("dev", always=True)
    assert not needs_code_approval("dev", always=False)
    assert not needs_code_approval("test", always=False)


def test_plan_rows_scanned_takes_widest_node_not_root() -> None:
    plan = {
        "Node Type": "Aggregate",
        "Plan Rows": 1,
        "Plans": [
            {
                "Node Type": "Hash Join",
                "Plan Rows": 5_000,
                "Plans": [
                    {"Node Type": "Seq Scan", "Plan Rows": 250_000},
                    {"Node Type": "Hash", "Plan Rows": 200, "Plans": [{"Plan Rows": 200}]},
                ],
            }
        ],
    }
    assert plan_rows_scanned(plan) == 250_000
    assert plan_rows_scanned({"Plan Rows": 7}) == 7
    assert plan_rows_scanned({}) == 0
