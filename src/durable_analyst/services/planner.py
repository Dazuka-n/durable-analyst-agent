"""Builds the analyst system prompt and the tool definitions the planner is bound to."""

from typing import Any

from durable_analyst.services.budget import StepBudget

DESCRIBE_SCHEMA = "describe_schema"
RUN_SQL = "run_sql"
EXECUTE_CODE = "execute_code"
FINAL_ANSWER = "final_answer"
TOOL_NAMES = (DESCRIBE_SCHEMA, RUN_SQL, EXECUTE_CODE, FINAL_ANSWER)
DATA_FILE = "data.json"  # where execute_code finds the last run_sql result

# Anthropic tool format; ChatAnthropic.bind_tools passes these through unchanged.
TOOLS: list[dict[str, Any]] = [
    {
        "name": DESCRIBE_SCHEMA,
        "description": "List tables, columns, types and comments of the warehouse. "
        "Call this first; never guess column names.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": RUN_SQL,
        "description": "Run exactly one read-only SELECT (Postgres dialect). Results are "
        f"truncated to max_rows and become /workspace/{DATA_FILE} for execute_code.",
        "input_schema": {
            "type": "object",
            "properties": {"sql": {"type": "string", "description": "A single SELECT."}},
            "required": ["sql"],
        },
    },
    {
        "name": EXECUTE_CODE,
        "description": "Run Python (pandas, matplotlib available) in an isolated sandbox with "
        f"no network. The latest run_sql result is at /workspace/{DATA_FILE} "
        "({columns, rows}). Write any files you want returned to /workspace/out/. "
        "Print what you need to read back.",
        "input_schema": {
            "type": "object",
            "properties": {"code": {"type": "string", "description": "Python source."}},
            "required": ["code"],
        },
    },
    {
        "name": FINAL_ANSWER,
        "description": "Finish the run with the answer for the user. Be concise; state numbers "
        "exactly as computed.",
        "input_schema": {
            "type": "object",
            "properties": {"answer": {"type": "string"}},
            "required": ["answer"],
        },
    },
]


def build_system_prompt(step: int, max_steps: int) -> str:
    """System prompt for one planner turn; the budget line changes every step.

    Args:
        step: Planner steps already spent.
        max_steps: Hard cap for this run.
    """
    remaining = StepBudget(max_steps).remaining(step)
    return (
        "You are a careful data analyst working over a read-only Postgres warehouse.\n"
        f"Tools: {', '.join(TOOL_NAMES)}.\n"
        "Rules:\n"
        f"1. Call {DESCRIBE_SCHEMA} before your first {RUN_SQL}; never guess columns.\n"
        f"2. Query with {RUN_SQL} before you compute with {EXECUTE_CODE}; prefer doing the "
        "math in SQL and use code only for percentiles, charts or reshaping.\n"
        "3. Call exactly one tool per turn.\n"
        f"4. Finish with {FINAL_ANSWER}. Report numbers exactly as returned, with units.\n"
        f"Step budget: {step} of {max_steps} steps used, {remaining} remaining. If one step "
        f"remains you must call {FINAL_ANSWER} with your best answer so far.\n"
        "Large scans and code execution may pause for human approval; if a tool result says "
        "the human rejected or edited your proposal, respect that decision."
    )
