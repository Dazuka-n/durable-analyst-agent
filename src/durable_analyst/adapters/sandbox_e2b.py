"""Hosted sandbox adapter (ADR-003 option 4). ``e2b_code_interpreter`` is an optional extra."""

import asyncio
import base64
import time
from typing import Any

from durable_analyst.core.exceptions import SandboxError
from durable_analyst.domain.models import SandboxResult

WORKSPACE = "/workspace"
OUT_DIR = f"{WORKSPACE}/out"


class E2BSandbox:
    """``CodeSandbox`` over e2b; one sandbox per execution, like the Docker adapter."""

    def __init__(self, api_key: str, timeout_s: int) -> None:
        self._api_key = api_key
        self._timeout_s = timeout_s

    async def run(self, code: str, inputs: dict[str, str], timeout_s: int) -> SandboxResult:
        """Upload inputs, run ``python /workspace/main.py``, pull ``/workspace/out``."""
        return await asyncio.to_thread(self._run_sync, code, inputs, timeout_s or self._timeout_s)

    def _run_sync(self, code: str, inputs: dict[str, str], timeout_s: int) -> SandboxResult:
        try:
            from e2b_code_interpreter import Sandbox  # lazy: optional dependency
        except ImportError as exc:  # pragma: no cover
            raise SandboxError(
                "e2b backend selected but e2b-code-interpreter is not installed"
            ) from exc
        t0 = time.perf_counter()
        sandbox: Any = Sandbox.create(api_key=self._api_key, timeout=timeout_s + 30)
        try:
            sandbox.files.make_dir(OUT_DIR)
            sandbox.files.write(f"{WORKSPACE}/main.py", code)
            for name, text in inputs.items():
                sandbox.files.write(f"{WORKSPACE}/{name}", text)
            timed_out = False
            try:
                result = sandbox.commands.run(
                    f"cd {WORKSPACE} && python main.py", timeout=timeout_s
                )
                stdout, stderr, exit_code = result.stdout, result.stderr, int(result.exit_code)
            except Exception as exc:
                timed_out = "timeout" in type(exc).__name__.lower()
                stdout = getattr(exc, "stdout", "")
                stderr = getattr(exc, "stderr", str(exc))
                exit_code = int(getattr(exc, "exit_code", 137))
            artifacts: dict[str, str] = {}
            for entry in sandbox.files.list(OUT_DIR):
                data = sandbox.files.read(entry.path, format="bytes")
                artifacts[entry.name] = base64.b64encode(bytes(data)).decode("ascii")
        finally:
            sandbox.kill()
        return SandboxResult(
            stdout=stdout,
            stderr=stderr,
            exit_code=exit_code,
            artifacts=artifacts,
            elapsed_ms=int((time.perf_counter() - t0) * 1000),
            timed_out=timed_out,
        )
