"""Map ``AppError`` subclasses to JSON responses; hide everything else behind a 500."""

import structlog
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from durable_analyst.core.exceptions import AppError
from durable_analyst.core.logging import get_logger

log = get_logger(__name__)


def _request_id() -> str | None:
    rid = structlog.contextvars.get_contextvars().get("request_id")
    return str(rid) if rid is not None else None


def _error_response(status: int, message: str, error_type: str) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"error": message, "type": error_type, "request_id": _request_id()},
    )


async def app_error_handler(_: Request, exc: Exception) -> JSONResponse:
    """Known failures carry their own status code and a safe message."""
    assert isinstance(exc, AppError)
    log.warning("app_error", type=type(exc).__name__, status=exc.status_code, error=exc.message)
    return _error_response(exc.status_code, exc.message, type(exc).__name__)


async def unhandled_error_handler(_: Request, exc: Exception) -> JSONResponse:
    """Anything unexpected is logged with its traceback and returned without detail."""
    log.error("unhandled_error", exc_info=exc)
    return _error_response(500, "internal server error", "InternalError")


def register_exception_handlers(app: FastAPI) -> None:
    """Attach both handlers to ``app``."""
    app.add_exception_handler(AppError, app_error_handler)
    app.add_exception_handler(Exception, unhandled_error_handler)
