"""Pure SQL guard: exactly one read-only statement (design from mcp-postgres-server ADR-003).

Layer two is the ``READ ONLY`` transaction + ``statement_timeout`` in the warehouse adapter.
"""

import re
from typing import cast

import sqlglot
from pydantic import BaseModel, ConfigDict
from sqlglot import exp

DIALECT = "postgres"
DENIED_FUNCTIONS = frozenset(
    {"pg_sleep", "pg_read_file", "pg_read_binary_file", "lo_import", "lo_export", "dblink", "copy"}
)
# Anything that mutates, anywhere in the tree (including inside a CTE).
_WRITE_NODES: tuple[type[exp.Expression], ...] = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Merge,
    exp.Create,
    exp.Drop,
    exp.Alter,
    exp.TruncateTable,
    exp.Command,
    exp.Copy,
    exp.Grant,
    exp.Set,
    exp.Transaction,
    exp.Commit,
    exp.Rollback,
)
_SELECT_ROOTS: tuple[type[exp.Expression], ...] = (exp.Select, exp.SetOperation)
# sqlglot parses EXPLAIN as an opaque Command, so the prefix is peeled off textually and the
# explained statement is guarded like any other.
_EXPLAIN_PREFIX = re.compile(r"^\s*EXPLAIN(\s*\([^)]*\))?\s+", re.IGNORECASE)


class GuardVerdict(BaseModel):
    """Result of guarding a statement; ``normalized_sql`` is set only when ``ok``."""

    model_config = ConfigDict(frozen=True)

    ok: bool
    reason: str | None = None
    normalized_sql: str | None = None


def _reject(reason: str) -> GuardVerdict:
    return GuardVerdict(ok=False, reason=reason)


def _is_select_like(node: exp.Expression) -> bool:
    if isinstance(node, exp.Subquery) and node.this is not None:
        return _is_select_like(node.this)
    return isinstance(node, _SELECT_ROOTS)


def _func_name(node: exp.Func) -> str:
    # Known functions carry their SQL name on the class; unknown ones are Anonymous with .name.
    if isinstance(node, exp.Anonymous):
        return node.name.lower()
    return node.sql_name().lower()


def guard_select(sql: str) -> GuardVerdict:
    """Decide whether ``sql`` is a single read-only SELECT/WITH/EXPLAIN statement.

    Args:
        sql: Raw statement text from the model.

    Returns:
        A verdict with the statement re-rendered in canonical Postgres SQL when accepted.
    """
    prefix = ""
    if match := _EXPLAIN_PREFIX.match(sql):
        prefix, sql = match.group(0).strip() + " ", sql[match.end() :]
    try:
        parsed = sqlglot.parse(sql, dialect=DIALECT)
    except sqlglot.errors.ParseError as exc:
        return _reject(f"parse error: {exc}")
    statements = [s for s in parsed if s is not None]
    if len(statements) != 1:
        return _reject(f"expected exactly one statement, got {len(statements)}")
    root = cast(exp.Expression, statements[0])
    if not _is_select_like(root):
        return _reject(f"only SELECT statements are allowed, got {type(root).__name__}")
    for node in root.walk():
        if isinstance(node, _WRITE_NODES):
            return _reject(f"write operation not allowed: {type(node).__name__}")
        if isinstance(node, exp.Func) and _func_name(node) in DENIED_FUNCTIONS:
            return _reject(f"function not allowed: {_func_name(node)}")
    return GuardVerdict(ok=True, normalized_sql=prefix + root.sql(dialect=DIALECT))
