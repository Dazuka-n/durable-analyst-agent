"""Scripted LLM and in-memory ports shared by unit and integration tests. No network, ever."""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from durable_analyst.adapters.runs import RunRow
from durable_analyst.domain.models import (
    QueryResult,
    RunStatus,
    SandboxResult,
    SchemaDescription,
    TableInfo,
)


def tool_call(name: str, args: dict[str, Any], call_id: str) -> AIMessage:
    """An AI turn that calls exactly one tool."""
    return AIMessage(
        content="", tool_calls=[{"name": name, "args": args, "id": call_id, "type": "tool_call"}]
    )


class ScriptedLLM(BaseChatModel):
    """Returns the scripted replies in order; repeats the last one when the script runs out."""

    replies: list[AIMessage]
    calls: int = 0

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        # Fresh copy: add_messages assigns ids and would dedupe a reused object.
        reply = self.replies[min(self.calls, len(self.replies) - 1)].model_copy(update={"id": None})
        self.calls += 1
        return ChatResult(generations=[ChatGeneration(message=reply)])

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
        return self


class FakeWarehouse:
    """Records the SQL it ran; every SELECT returns one row."""

    def __init__(self, estimated_rows: int = 10) -> None:
        self.estimated_rows = estimated_rows
        self.executed: list[str] = []

    async def describe_schema(self) -> SchemaDescription:
        return SchemaDescription(
            text="orders(id integer, total numeric)", tables=[TableInfo(name="orders", columns=[])]
        )

    async def estimate_rows(self, sql: str) -> int:
        return self.estimated_rows

    async def run_select(self, sql: str, max_rows: int, timeout_ms: int) -> QueryResult:
        self.executed.append(sql)
        return QueryResult(columns=["n"], rows=[[42]], row_count=1)


class FakeSandbox:
    """Echoes the code length; records what ran."""

    def __init__(self) -> None:
        self.executed: list[str] = []
        self.inputs: list[dict[str, str]] = []

    async def run(self, code: str, inputs: dict[str, str], timeout_s: int) -> SandboxResult:
        self.executed.append(code)
        self.inputs.append(inputs)
        return SandboxResult(
            stdout=f"ran {len(code)} chars", stderr="", exit_code=0, artifacts={"out.txt": "aGk="}
        )


class MemoryRunRepository:
    """Dict-backed ``RunRepository``."""

    def __init__(self) -> None:
        self.rows: dict[str, RunRow] = {}
        self.evals: list[tuple[str, str, bool, Any]] = []

    async def create(self, thread_id: str, question: str) -> None:
        now = datetime.now(UTC)
        self.rows[thread_id] = RunRow(thread_id, question, RunStatus.RUNNING, None, 0, now, now)

    async def update_status(
        self, thread_id: str, status: RunStatus, *, answer: str | None = None, steps: int = 0
    ) -> None:
        row = self.rows[thread_id]
        self.rows[thread_id] = RunRow(
            row.thread_id,
            row.question,
            status,
            answer if answer is not None else row.answer,
            max(steps, row.steps),
            row.created_at,
            datetime.now(UTC),
        )

    async def get(self, thread_id: str) -> RunRow | None:
        return self.rows.get(thread_id)

    async def list_recent(self, limit: int = 20) -> Sequence[RunRow]:
        return sorted(self.rows.values(), key=lambda r: r.created_at, reverse=True)[:limit]

    async def record_eval(self, thread_id: str, task_id: str, passed: bool, result: Any) -> None:
        self.evals.append((thread_id, task_id, passed, result))
