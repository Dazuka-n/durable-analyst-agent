"""What the graph nodes need, injected by ``core/container.py`` (or fakes in tests)."""

from dataclasses import dataclass

from langchain_core.language_models import BaseChatModel

from durable_analyst.domain.ports import CodeSandbox, DataWarehouse


@dataclass(frozen=True)
class GraphDeps:
    """Ports plus the handful of settings the nodes read."""

    llm: BaseChatModel
    warehouse: DataWarehouse
    sandbox: CodeSandbox
    max_steps: int = 12
    approval_row_threshold: int = 100_000
    always_approve_code: bool = False
    env: str = "dev"
    max_rows: int = 500
    statement_timeout_ms: int = 10_000
    sandbox_timeout_s: int = 30
