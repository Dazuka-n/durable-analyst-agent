"""Immutable domain objects. No I/O here."""

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


class RunStatus(StrEnum):
    """Lifecycle of one analyst run (one LangGraph thread, ADR-001)."""

    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ToolCallRecord(_Frozen):
    """One executed tool call, as graded by the trajectory eval (ADR-004)."""

    step: int
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)
    result_preview: str = ""
    elapsed_ms: int = 0
    error: str | None = None


class ApprovalRequest(_Frozen):
    """What the graph pauses on inside ``interrupt()`` (ADR-002)."""

    kind: Literal["sql", "code"]
    proposal: str
    reason: str
    estimated_rows: int | None = None


class ApprovalDecision(_Frozen):
    """The human's answer, passed back via ``Command(resume=...)`` (ADR-002)."""

    approved: bool
    edited_input: str | None = None
    reason: str | None = None


class RunSummary(_Frozen):
    """Read model for ``GET /runs/{thread_id}``."""

    thread_id: str
    status: RunStatus
    question: str
    answer: str | None = None
    steps: int = 0
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    pending_approval: ApprovalRequest | None = None
    created_at: datetime
    updated_at: datetime


class SandboxResult(_Frozen):
    """Outcome of one sandboxed execution (ADR-003)."""

    stdout: str
    stderr: str
    exit_code: int
    artifacts: dict[str, str] = Field(default_factory=dict)  # name -> base64 bytes
    elapsed_ms: int = 0
    timed_out: bool = False


class QueryResult(_Frozen):
    """Rows from one guarded SELECT."""

    columns: list[str]
    rows: list[list[Any]]
    row_count: int
    truncated: bool = False
    elapsed_ms: int = 0


class ColumnInfo(_Frozen):
    """One column of the analysed schema."""

    name: str
    data_type: str
    comment: str | None = None


class TableInfo(_Frozen):
    """One table of the analysed schema."""

    name: str
    columns: list[ColumnInfo]
    comment: str | None = None


class SchemaDescription(_Frozen):
    """Compact text for the model plus the structured form it was built from."""

    text: str
    tables: list[TableInfo]
