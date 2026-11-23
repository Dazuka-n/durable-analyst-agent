"""Prometheus metrics. Module-level so every layer shares one registry."""

from prometheus_client import Counter, Histogram

AGENT_RUNS_TOTAL = Counter("agent_runs_total", "Runs by terminal status", ["status"])
AGENT_STEPS_TOTAL = Counter("agent_steps_total", "Planner steps (LLM calls) taken")
AGENT_TOOL_LATENCY = Histogram(
    "agent_tool_latency_seconds",
    "Tool execution latency",
    ["tool"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60),
)
AGENT_SANDBOX_RUNS_TOTAL = Counter(
    "agent_sandbox_runs_total", "Sandbox executions by outcome", ["outcome"]
)
