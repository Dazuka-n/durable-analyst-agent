"""``python -m durable_analyst.api`` runs uvicorn with the configured host/port."""

import uvicorn

from durable_analyst.core.config import get_settings


def main() -> None:
    """Serve the app."""
    settings = get_settings()
    uvicorn.run(
        "durable_analyst.api.app:create_app",
        factory=True,
        host=settings.host,
        port=settings.port,
        log_level=settings.log_level.lower(),
    )


if __name__ == "__main__":
    main()
