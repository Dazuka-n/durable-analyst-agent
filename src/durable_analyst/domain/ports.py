"""Capability protocols. Services depend on these, adapters implement them."""

from collections.abc import Sequence
from datetime import datetime
from typing import Any, Protocol

from durable_analyst.domain.models import (
    QueryResult,
    RunStatus,
    SandboxResult,
    SchemaDescription,
)


class DataWarehouse(Protocol):
    """Read-only access to the analysed database."""

    async def describe_schema(self) -> SchemaDescription: ...

    async def estimate_rows(self, sql: str) -> int: ...

    async def run_select(self, sql: str, max_rows: int, timeout_ms: int) -> QueryResult: ...


class CodeSandbox(Protocol):
    """Runs untrusted Python outside the service process (ADR-003)."""

    async def run(self, code: str, inputs: dict[str, str], timeout_s: int) -> SandboxResult: ...


class RunRecord(Protocol):
    """Row shape returned by ``RunRepository``."""

    @property
    def thread_id(self) -> str: ...

    @property
    def question(self) -> str: ...

    @property
    def status(self) -> RunStatus: ...

    @property
    def answer(self) -> str | None: ...

    @property
    def steps(self) -> int: ...

    @property
    def created_at(self) -> datetime: ...

    @property
    def updated_at(self) -> datetime: ...


class RunRepository(Protocol):
    """Run metadata next to the checkpoints (ADR-001)."""

    async def create(self, thread_id: str, question: str) -> None: ...

    async def update_status(
        self, thread_id: str, status: RunStatus, *, answer: str | None = None, steps: int = 0
    ) -> None: ...

    async def get(self, thread_id: str) -> RunRecord | None: ...

    async def list_recent(self, limit: int = 20) -> Sequence[RunRecord]: ...

    async def record_eval(
        self, thread_id: str, task_id: str, passed: bool, result: Any
    ) -> None: ...
