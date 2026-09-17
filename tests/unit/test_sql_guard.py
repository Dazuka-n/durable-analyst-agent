import pytest

from durable_analyst.services.sql_guard import guard_select


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1",
        "select id, total from orders where total > 10 order by total desc limit 5",
        "WITH t AS (SELECT customer_id, sum(total) s FROM orders GROUP BY 1) SELECT * FROM t",
        "SELECT a.id FROM orders a JOIN customers c ON c.id = a.customer_id",
        "SELECT * FROM products UNION ALL SELECT * FROM products",
        "SELECT count(*) FROM (SELECT 1 AS x) sub",
        "EXPLAIN SELECT 1 FROM orders",
        "EXPLAIN (FORMAT JSON) SELECT count(*) FROM orders",
    ],
)
def test_accepts_single_read_only_statements(sql: str) -> None:
    verdict = guard_select(sql)
    assert verdict.ok, verdict.reason
    assert verdict.normalized_sql


def test_explain_prefix_is_preserved_in_normalized_sql() -> None:
    verdict = guard_select("explain (format json) select 1")
    assert verdict.ok
    assert verdict.normalized_sql is not None
    assert verdict.normalized_sql.lower().startswith("explain (format json) select")


@pytest.mark.parametrize(
    ("sql", "fragment"),
    [
        ("DELETE FROM orders", "only SELECT"),
        ("UPDATE orders SET total = 0", "only SELECT"),
        ("INSERT INTO orders VALUES (1)", "only SELECT"),
        ("DROP TABLE orders", "only SELECT"),
        ("SELECT 1; SELECT 2", "exactly one statement"),
        ("WITH d AS (DELETE FROM orders RETURNING id) SELECT * FROM d", "write operation"),
        ("SELECT pg_sleep(10)", "function not allowed: pg_sleep"),
        ("SELECT pg_read_file('/etc/passwd')", "function not allowed"),
        ("SELECT * FROM dblink('x', 'select 1') AS t(a int)", "function not allowed: dblink"),
        ("SELECT FROM WHERE", "parse error"),
        ("", "exactly one statement"),
    ],
)
def test_rejects_writes_multistatement_and_denied_functions(sql: str, fragment: str) -> None:
    verdict = guard_select(sql)
    assert not verdict.ok
    assert verdict.reason is not None
    assert fragment.lower() in verdict.reason.lower()
    assert verdict.normalized_sql is None


def test_update_inside_string_literal_is_fine() -> None:
    assert guard_select("SELECT 'UPDATE orders' AS note").ok


def test_normalized_sql_is_canonical_postgres() -> None:
    verdict = guard_select("select   a,b   from t")
    assert verdict.normalized_sql == "SELECT a, b FROM t"
