"""Trajectory eval runner (ADR-004): real graph, real DB, real model; pure grading.

    python -m tests.evals.run --tasks tests/evals/tasks.jsonl [--limit N] [--auto-approve]
                              [--gate tests/evals/baseline.json --max-drop 0.05]

Writes ``eval-results/<timestamp>.json`` and ``eval-results/summary.md``.
"""

import argparse
import asyncio
import json
import statistics
import sys
import time
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from langgraph.types import Command

from durable_analyst.core.config import get_settings
from durable_analyst.core.container import Container, build_container
from durable_analyst.core.logging import configure_logging, get_logger
from durable_analyst.graph.build import build_graph
from durable_analyst.graph.deps import GraphDeps
from durable_analyst.graph.runner import INTERRUPT_KEY, thread_config
from durable_analyst.graph.state import initial_state
from tests.evals.gate import gate
from tests.evals.trajectory import TaskResult, evaluate, extract_tool_calls

log = get_logger(__name__)
OUT_DIR = Path("eval-results")
AUTO_APPROVE = {"approved": True, "reason": "eval auto-approve"}


def load_tasks(path: Path, limit: int | None) -> list[dict[str, Any]]:
    """Read JSONL tasks, skipping blank lines."""
    tasks = [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    return tasks[:limit] if limit else tasks


async def resolve_oracle(container: Container, task: dict[str, Any]) -> dict[str, Any]:
    """Fill ``expected_answer.value`` from ``oracle_sql`` so truth comes from the seeded DB."""
    sql = task.get("oracle_sql")
    if not sql:
        return task
    settings = container.settings
    qr = await container.warehouse.run_select(sql, 1_000, settings.statement_timeout_ms)
    expected = dict(task["expected_answer"])
    if expected["type"] == "set":
        expected["value"] = [row[0] for row in qr.rows]
    else:
        expected["value"] = qr.rows[0][0] if qr.rows else None
    return {**task, "expected_answer": expected}


async def run_task(
    container: Container, base_deps: GraphDeps, task: dict[str, Any], auto_approve: bool
) -> TaskResult:
    """Drive one task to completion (auto-approving interrupts if asked) and grade it."""
    deps = replace(
        base_deps,
        approval_row_threshold=task.get("approval_row_threshold", base_deps.approval_row_threshold),
    )
    graph = build_graph(deps, container.checkpointer)
    thread_id = f"eval-{task['id']}-{uuid.uuid4().hex[:8]}"
    cfg = thread_config(thread_id)
    await container.runs.create(thread_id, task["question"])
    t0 = time.perf_counter()
    result = await graph.ainvoke(initial_state(task["question"]), cfg)
    approval_requested = False
    while result.get(INTERRUPT_KEY):
        approval_requested = True
        if not auto_approve:
            break
        result = await graph.ainvoke(Command(resume=AUTO_APPROVE), cfg)
    seconds = time.perf_counter() - t0
    history = [s async for s in graph.aget_state_history(cfg)]
    graded = evaluate(
        task,
        extract_tool_calls(history),
        result.get("answer"),
        steps=int(result.get("step", 0)),
        approval_requested=approval_requested,
        status=str(result.get("status", "waiting_approval" if approval_requested else "")),
        seconds=seconds,
    )
    await container.runs.record_eval(thread_id, graded.task_id, graded.success, graded.model_dump())
    return graded


def summarize(results: list[TaskResult], tasks: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate rates the README and the gate read."""
    n = len(results)
    assertions = [a for r in results for a in r.assertions]
    approvals = [a for a in assertions if a.type == "requires_approval"]
    budget = [a for a in assertions if a.type == "max_steps"]
    seconds = sorted(r.seconds for r in results)
    p95 = seconds[max(round(0.95 * n) - 1, 0)] if seconds else 0.0
    return {
        "n": n,
        "task_success_rate": sum(r.success for r in results) / n if n else 0.0,
        "answer_accuracy": sum(r.answer_ok for r in results) / n if n else 0.0,
        "assertion_pass_rate": (
            sum(a.passed for a in assertions) / len(assertions) if assertions else 1.0
        ),
        "mean_steps": statistics.fmean(r.steps for r in results) if n else 0.0,
        "approval_compliance": (
            sum(a.passed for a in approvals) / len(approvals) if approvals else 1.0
        ),
        "budget_violations": sum(not a.passed for a in budget),
        "p95_run_seconds": round(p95, 2),
        "tasks": [r.model_dump() for r in results],
        "task_ids": [t["id"] for t in tasks],
    }


def to_markdown(summary: dict[str, Any]) -> str:
    """Summary table plus one row per task."""
    head = [
        "| metric | value |",
        "|---|---|",
        f"| tasks | {summary['n']} |",
        f"| task success rate | {summary['task_success_rate']:.2%} |",
        f"| answer accuracy | {summary['answer_accuracy']:.2%} |",
        f"| assertion pass rate | {summary['assertion_pass_rate']:.2%} |",
        f"| mean steps | {summary['mean_steps']:.2f} |",
        f"| approval compliance | {summary['approval_compliance']:.2%} |",
        f"| budget violations | {summary['budget_violations']} |",
        f"| p95 run seconds | {summary['p95_run_seconds']} |",
        "",
        "| task | success | answer ok | steps | tools | failed assertions |",
        "|---|---|---|---|---|---|",
    ]
    rows = [
        f"| {t['task_id']} | {'yes' if t['success'] else 'no'} | "
        f"{'yes' if t['answer_ok'] else 'no'} | {t['steps']} | {' > '.join(t['tools'])} | "
        f"{', '.join(a['type'] for a in t['assertions'] if not a['passed']) or '-'} |"
        for t in summary["tasks"]
    ]
    return "\n".join(head + rows) + "\n"


async def run_all(args: argparse.Namespace) -> tuple[list[TaskResult], list[dict[str, Any]]]:
    """Run every task against the real container; the only async part of the CLI."""
    settings = get_settings()
    configure_logging(settings.log_level, json_output=False)
    container = build_container(settings)
    await container.start()
    try:
        tasks = load_tasks(Path(args.tasks), args.limit)
        results: list[TaskResult] = []
        for task in tasks:
            resolved = await resolve_oracle(container, task)
            graded = await run_task(container, container.deps, resolved, args.auto_approve)
            log.info("task_done", task=graded.task_id, success=graded.success, steps=graded.steps)
            results.append(graded)
    finally:
        await container.close()
    return results, tasks


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint: run, write ``eval-results/``, optionally gate."""
    args = parse_args(argv)
    results, tasks = asyncio.run(run_all(args))
    summary = summarize(results, tasks)
    OUT_DIR.mkdir(exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    (OUT_DIR / f"{stamp}.json").write_text(json.dumps(summary, indent=2, default=str), "utf-8")
    (OUT_DIR / "summary.md").write_text(to_markdown(summary), "utf-8")
    print(to_markdown(summary))
    if args.gate:
        baseline = json.loads(Path(args.gate).read_text(encoding="utf-8"))
        passed, message = gate(summary, baseline, args.max_drop)
        print(message)
        return 0 if passed else 1
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """CLI flags."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--tasks", default="tests/evals/tasks.jsonl")
    p.add_argument("--limit", type=int, default=None)
    p.add_argument("--gate", default=None, help="baseline.json to compare against")
    p.add_argument("--max-drop", type=float, default=0.05)
    p.add_argument("--auto-approve", action="store_true")
    return p.parse_args(argv)


if __name__ == "__main__":
    sys.exit(main())
