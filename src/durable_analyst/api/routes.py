"""HTTP routes. The driver comes from ``app.state`` so tests can swap in a stubbed container."""

import base64
import mimetypes

from fastapi import APIRouter, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from durable_analyst.api.schemas import (
    Accepted,
    ApproveBody,
    CheckpointEntry,
    RunCreate,
    RunCreated,
    RunDetail,
)
from durable_analyst.domain.models import ApprovalDecision, RunStatus
from durable_analyst.graph.runner import RunDriver

router = APIRouter()


def _driver(request: Request) -> RunDriver:
    driver: RunDriver = request.app.state.driver
    return driver


@router.post("/runs", response_model=RunCreated, status_code=202)
async def create_run(body: RunCreate, request: Request) -> RunCreated:
    """Start a run; the graph executes in the background."""
    thread_id = await _driver(request).start(body.question)
    return RunCreated(thread_id=thread_id, id=thread_id, status=RunStatus.RUNNING)


@router.get("/runs/{thread_id}", response_model=RunDetail)
async def get_run(thread_id: str, request: Request) -> RunDetail:
    """Status, answer, pending approval and the tool-call history so far."""
    return RunDetail.from_summary(await _driver(request).summary(thread_id))


@router.post("/runs/{thread_id}/approve", response_model=Accepted, status_code=202)
async def approve_run(thread_id: str, body: ApproveBody, request: Request) -> Accepted:
    """Answer a pending approval (ADR-002). 409 when the run is not waiting."""
    decision = ApprovalDecision(
        approved=body.approved, edited_input=body.edited_input, reason=body.reason
    )
    await _driver(request).approve(thread_id, decision)
    return Accepted(thread_id=thread_id, id=thread_id, status=RunStatus.RUNNING)


@router.post("/runs/{thread_id}/resume", response_model=Accepted, status_code=202)
async def resume_run(thread_id: str, request: Request) -> Accepted:
    """Continue from the last checkpoint after a crash (ADR-001)."""
    await _driver(request).resume(thread_id)
    return Accepted(thread_id=thread_id, id=thread_id, status=RunStatus.RUNNING)


@router.get("/runs/{thread_id}/history", response_model=list[CheckpointEntry])
async def run_history(thread_id: str, request: Request) -> list[CheckpointEntry]:
    """Checkpoint list, newest first."""
    return [CheckpointEntry(**e) for e in await _driver(request).history(thread_id)]


@router.get("/runs/{thread_id}/artifacts/{name}")
async def run_artifact(thread_id: str, name: str, request: Request) -> Response:
    """Raw bytes of a sandbox artifact."""
    data = base64.b64decode(await _driver(request).artifact(thread_id, name))
    media_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
    return Response(content=data, media_type=media_type)


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    """Liveness."""
    return {"status": "ok"}


@router.get("/metrics")
async def metrics() -> Response:
    """Prometheus scrape endpoint."""
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)
