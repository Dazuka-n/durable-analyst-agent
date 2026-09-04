"""FastAPI application factory. Importing this module opens no connections."""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response

from durable_analyst.api.errors import register_exception_handlers
from durable_analyst.api.routes import router
from durable_analyst.core.config import get_settings
from durable_analyst.core.container import build_container
from durable_analyst.core.logging import configure_logging, request_context
from durable_analyst.graph.runner import RunDriver

REQUEST_ID_HEADER = "X-Request-ID"


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    configure_logging(settings.log_level, json_output=settings.env != "dev")
    container = build_container(settings)
    await container.start()  # fails fast if migrations have not run
    app.state.container = container
    app.state.driver = RunDriver(container.graph, container.runs)
    try:
        yield
    finally:
        await app.state.driver.close()
        await container.close()


async def _request_id_middleware(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """Bind a request id to every log line of the request and echo it back."""
    with request_context(request.headers.get(REQUEST_ID_HEADER)) as rid:
        response = await call_next(request)
        response.headers[REQUEST_ID_HEADER] = rid
    return response


def create_app(*, lifespan: bool = True) -> FastAPI:
    """Build the app. ``lifespan=False`` lets tests install their own container/driver."""
    app = FastAPI(
        title="durable-analyst-agent", version="0.1.0", lifespan=_lifespan if lifespan else None
    )
    app.middleware("http")(_request_id_middleware)
    register_exception_handlers(app)
    app.include_router(router)
    return app
