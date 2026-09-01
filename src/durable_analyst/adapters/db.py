"""One psycopg pool shared by the checkpointer and the run repository."""

from typing import Any

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

# Checkpointer tables land in the first schema on the search_path (ADR-001); our own tables are
# always written fully qualified as public.<table>.
SEARCH_PATH = "checkpoints,public"


def make_pool(dsn: str, *, max_size: int = 8) -> AsyncConnectionPool[Any]:
    """Build (but do not open) a pool with the connection settings AsyncPostgresSaver expects."""
    return AsyncConnectionPool(
        dsn,
        open=False,
        min_size=1,
        max_size=max_size,
        kwargs={
            "autocommit": True,
            "prepare_threshold": 0,
            "row_factory": dict_row,
            "options": f"-c search_path={SEARCH_PATH}",
        },
    )
