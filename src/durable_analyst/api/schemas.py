"""Request/response bodies. Domain models are reused where the shape already matches."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from durable_analyst.domain.models import ApprovalRequest, RunStatus, RunSummary, ToolCallRecord


class RunCreate(BaseModel):
    """``POST /runs``."""

    question: str = Field(min_length=1, max_length=4_000)


class RunCreated(BaseModel):
    """``id`` duplicates ``thread_id`` for clients that expect a generic resource id."""

    thread_id: str
    id: str
    status: RunStatus


class ApproveBody(BaseModel):
    """``POST /runs/{id}/approve``."""

    approved: bool
    edited_input: str | None = None
    reason: str | None = None


class HistoryEntry(BaseModel):
    """One executed tool call, flattened for the UI."""

    step: int
    tool: str
    summary: str


class RunDetail(BaseModel):
    """``GET /runs/{id}``."""

    thread_id: str
    id: str
    status: RunStatus
    question: str
    answer: str | None
    steps: int
    pending_approval: ApprovalRequest | None
    tool_calls: list[ToolCallRecord]
    history: list[HistoryEntry]
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_summary(cls, s: RunSummary, preview_chars: int = 200) -> "RunDetail":
        """Flatten a ``RunSummary``."""
        return cls(
            thread_id=s.thread_id,
            id=s.thread_id,
            status=s.status,
            question=s.question,
            answer=s.answer,
            steps=s.steps,
            pending_approval=s.pending_approval,
            tool_calls=s.tool_calls,
            history=[
                HistoryEntry(
                    step=c.step, tool=c.tool, summary=(c.error or c.result_preview)[:preview_chars]
                )
                for c in s.tool_calls
            ],
            created_at=s.created_at,
            updated_at=s.updated_at,
        )


class Accepted(BaseModel):
    """Background work was scheduled."""

    thread_id: str
    id: str
    status: RunStatus


class CheckpointEntry(BaseModel):
    """``GET /runs/{id}/history`` row."""

    checkpoint_id: str | None
    step: int | None
    source: str | None
    next: list[str]
    tool_calls: list[str]
    created_at: Any = None
