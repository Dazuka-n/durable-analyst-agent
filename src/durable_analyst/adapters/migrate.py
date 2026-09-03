"""Apply ``migrations/*.sql`` in order, then let the checkpointer create its tables.

Idempotent: applied files are recorded in ``schema_migrations`` and the checkpointer's
``setup()`` is itself idempotent. Runs on every compose up.

    python -m durable_analyst.adapters.migrate
"""

import asyncio
import sys
from pathlib import Path

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from durable_analyst.adapters.db import make_pool
from durable_analyst.core.config import get_settings
from durable_analyst.core.logging import configure_logging, get_logger
from durable_analyst.graph.serde import make_serde

log = get_logger(__name__)

# Source checkout first, then the container layout (/app/src + /app/migrations).
MIGRATION_DIRS = (
    Path(__file__).resolve().parents[3] / "migrations",
    Path("/app/migrations"),
)


def find_migrations_dir() -> Path:
    """First candidate directory that exists."""
    for candidate in MIGRATION_DIRS:
        if candidate.is_dir():
            return candidate
    raise FileNotFoundError(f"no migrations directory among {MIGRATION_DIRS}")


async def migrate(dsn: str, migrations_dir: Path | None = None) -> list[str]:
    """Apply pending SQL files and set up the checkpointer. Returns the files applied now."""
    directory = migrations_dir or find_migrations_dir()
    pool = make_pool(dsn, max_size=2)
    await pool.open()
    applied: list[str] = []
    try:
        async with pool.connection() as conn:
            # Bootstrap table lives in public so it is found before the checkpoints schema exists.
            await conn.execute(
                "CREATE TABLE IF NOT EXISTS public.schema_migrations "
                "(name TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
            )
            cur = await conn.execute("SELECT name FROM public.schema_migrations")
            done = {r["name"] for r in await cur.fetchall()}
            for path in sorted(directory.glob("*.sql")):
                if path.name in done:
                    continue
                await conn.execute(path.read_text(encoding="utf-8"))
                await conn.execute(
                    "INSERT INTO public.schema_migrations (name) VALUES (%s)", (path.name,)
                )
                applied.append(path.name)
                log.info("migration_applied", name=path.name)
        # Checkpointer tables go into the first schema of the pool's search_path.
        await AsyncPostgresSaver(pool, serde=make_serde()).setup()
    finally:
        await pool.close()
    return applied


def main() -> int:
    """CLI entrypoint."""
    settings = get_settings()
    configure_logging(settings.log_level, json_output=settings.env != "dev")
    applied = asyncio.run(migrate(settings.database_url))
    log.info("migrate_done", applied=applied)
    return 0


if __name__ == "__main__":
    sys.exit(main())
