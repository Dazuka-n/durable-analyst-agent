"""Drives graph invocations in background tasks and reads run state back (ADR-001/002).

The API never awaits a graph run: ``start``/``approve``/``resume`` schedule a task and return.
A crash mid-run leaves the last checkpoint in Postgres; ``resume`` picks it up.
"""

import asyncio
import uuid
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, StateSnapshot

from durable_analyst.core.exceptions import ApprovalRequiredError, NotFoundError
from durable_analyst.core.logging import get_logger
from durable_analyst.core.metrics import AGENT_RUNS_TOTAL
from durable_analyst.domain.models import ApprovalDecision, ApprovalRequest, RunStatus, RunSummary
from durable_analyst.domain.ports import RunRepository
from durable_analyst.graph.state import AnalystState, initial_state

log = get_logger(__name__)

INTERRUPT_KEY = "__interrupt__"


def thread_config(thread_id: str) -> RunnableConfig:
    """LangGraph addresses a run by thread_id."""
    return {"configurable": {"thread_id": thread_id}}


def status_from_result(result: dict[str, Any]) -> RunStatus:
    """Terminal status of an ``ainvoke`` result; an interrupt means we are waiting."""
    if result.get(INTERRUPT_KEY):
        return RunStatus.WAITING_APPROVAL
    return RunStatus(result.get("status", RunStatus.FAILED))


class RunDriver:
    """Owns the background tasks for one process."""

    def __init__(
        self,
        graph: CompiledStateGraph[AnalystState, None, AnalystState, AnalystState],
        runs: RunRepository,
    ) -> None:
        self._graph = graph
        self._runs = runs
        self._tasks: set[asyncio.Task[None]] = set()

    def _spawn(self, thread_id: str, graph_input: Any) -> None:
        task = asyncio.create_task(self._drive(thread_id, graph_input))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _drive(self, thread_id: str, graph_input: Any) -> None:
        try:
            result = await self._graph.ainvoke(graph_input, thread_config(thread_id))
            status = status_from_result(result)
            await self._runs.update_status(
                thread_id, status, answer=result.get("answer"), steps=int(result.get("step", 0))
            )
            if status is RunStatus.CANCELLED:
                AGENT_RUNS_TOTAL.labels(status=status.value).inc()
        except Exception as exc:
            log.error("run_failed", thread_id=thread_id, error=str(exc), exc_info=exc)
            AGENT_RUNS_TOTAL.labels(status=RunStatus.FAILED.value).inc()
            await self._runs.update_status(thread_id, RunStatus.FAILED, answer=f"error: {exc}")

    async def start(self, question: str) -> str:
        """Create a run and kick off the graph."""
        thread_id = uuid.uuid4().hex
        await self._runs.create(thread_id, question)
        self._spawn(thread_id, initial_state(question))
        return thread_id

    async def _snapshot(self, thread_id: str) -> StateSnapshot:
        if await self._runs.get(thread_id) is None:
            raise NotFoundError(f"run {thread_id} not found")
        return await self._graph.aget_state(thread_config(thread_id))

    async def approve(self, thread_id: str, decision: ApprovalDecision) -> None:
        """Resume an interrupted run with the human's decision (ADR-002)."""
        snap = await self._snapshot(thread_id)
        if not snap.interrupts:
            raise ApprovalRequiredError(f"run {thread_id} is not waiting for approval")
        await self._runs.update_status(thread_id, RunStatus.RUNNING)
        self._spawn(thread_id, Command(resume=decision.model_dump()))

    async def resume(self, thread_id: str) -> None:
        """Continue from the last checkpoint after a crash; a no-op input re-enters the graph."""
        snap = await self._snapshot(thread_id)
        if not snap.next:
            raise ApprovalRequiredError(f"run {thread_id} has already finished")
        await self._runs.update_status(thread_id, RunStatus.RUNNING)
        self._spawn(thread_id, None)

    async def summary(self, thread_id: str) -> RunSummary:
        """Repo row merged with the live checkpoint (tool calls, pending approval)."""
        record = await self._runs.get(thread_id)
        if record is None:
            raise NotFoundError(f"run {thread_id} not found")
        snap = await self._graph.aget_state(thread_config(thread_id))
        values: dict[str, Any] = snap.values or {}
        pending: ApprovalRequest | None = values.get("pending_approval")
        status = RunStatus.WAITING_APPROVAL if snap.interrupts else record.status
        return RunSummary(
            thread_id=thread_id,
            status=status,
            question=record.question,
            answer=values.get("answer") or record.answer,
            steps=max(int(values.get("step", 0)), record.steps),
            tool_calls=list(values.get("tool_calls", [])),
            pending_approval=pending if status is RunStatus.WAITING_APPROVAL else None,
            created_at=record.created_at,
            updated_at=record.updated_at,
        )

    async def history(self, thread_id: str) -> list[dict[str, Any]]:
        """Checkpoint list, newest first, from ``aget_state_history`` (ADR-001 time travel)."""
        await self._snapshot(thread_id)
        entries = []
        async for snap in self._graph.aget_state_history(thread_config(thread_id)):
            calls = snap.values.get("tool_calls", []) if snap.values else []
            entries.append(
                {
                    "checkpoint_id": snap.config["configurable"].get("checkpoint_id"),
                    "step": snap.metadata.get("step") if snap.metadata else None,
                    "source": snap.metadata.get("source") if snap.metadata else None,
                    "next": list(snap.next),
                    "tool_calls": [c.tool for c in calls],
                    "created_at": snap.created_at,
                }
            )
        return entries

    async def artifact(self, thread_id: str, name: str) -> str:
        """Base64 content of one sandbox artifact."""
        snap = await self._snapshot(thread_id)
        artifacts: dict[str, str] = (snap.values or {}).get("artifacts", {})
        if name not in artifacts:
            raise NotFoundError(f"artifact {name} not found on run {thread_id}")
        return artifacts[name]

    async def close(self) -> None:
        """Cancel in-flight tasks; their last checkpoint stays resumable."""
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
