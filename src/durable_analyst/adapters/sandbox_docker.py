"""One throwaway Docker container per execution (ADR-003).

No bind mounts: the API may itself run in a container talking to the host daemon, so files
travel through ``put_archive``/``get_archive``. ``/workspace`` is a tmpfs, which only exists
once the container is running, so the container starts first, waits for a ``.ready`` marker,
and the tar (code, inputs, marker last) is pushed after ``start()``.
"""

import asyncio
import base64
import io
import tarfile
import time
from typing import Any

import docker
import requests
from docker.errors import DockerException
from docker.models.containers import Container

from durable_analyst.core.exceptions import SandboxError
from durable_analyst.core.logging import get_logger
from durable_analyst.domain.models import SandboxResult

log = get_logger(__name__)

WORKSPACE = "/workspace"
OUT_DIR = "out"
MAIN_FILE = "main.py"
READY_MARKER = ".ready"
SANDBOX_UID = 65534  # nobody; matches the image's USER
MAX_ARTIFACT_BYTES = 5 * 1024 * 1024
KILLED_EXIT_CODE = 137
# Poll for the marker (<=10s), create the output dir on the tmpfs, then run the code.
ENTRYPOINT = (
    f"i=0; while [ ! -f {WORKSPACE}/{READY_MARKER} ]; do i=$((i+1)); "
    f"[ $i -gt 100 ] && exit 125; sleep 0.1; done; "
    f"mkdir -p {WORKSPACE}/{OUT_DIR}; exec python {WORKSPACE}/{MAIN_FILE}"
)


def build_input_tar(code: str, inputs: dict[str, str]) -> bytes:
    """Tar with the code, every input file and the ready marker last (extraction is ordered)."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, text in [(MAIN_FILE, code), *inputs.items(), (READY_MARKER, "")]:
            data = text.encode("utf-8")
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            info.mode = 0o644
            info.uid = info.gid = SANDBOX_UID
            info.mtime = int(time.time())
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def extract_artifacts(chunks: Any) -> dict[str, str]:
    """Flatten ``get_archive`` output into {filename: base64}."""
    raw = b"".join(chunks)
    artifacts: dict[str, str] = {}
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r") as tar:
        for member in tar.getmembers():
            if not member.isfile() or member.size > MAX_ARTIFACT_BYTES:
                continue
            handle = tar.extractfile(member)
            if handle is None:
                continue
            name = member.name.split("/", 1)[1] if "/" in member.name else member.name
            artifacts[name] = base64.b64encode(handle.read()).decode("ascii")
    return artifacts


class DockerSandbox:
    """``CodeSandbox`` over the Docker SDK; blocking calls run in a worker thread."""

    def __init__(self, image: str, timeout_s: int, memory_mb: int) -> None:
        self._image = image
        self._timeout_s = timeout_s
        self._memory_mb = memory_mb
        self._client: docker.DockerClient | None = None

    def _get_client(self) -> docker.DockerClient:
        if self._client is None:
            self._client = docker.from_env()
        return self._client

    async def run(self, code: str, inputs: dict[str, str], timeout_s: int) -> SandboxResult:
        """Execute ``code`` with ``inputs`` as files in ``/workspace``."""
        try:
            return await asyncio.to_thread(
                self._run_sync, code, inputs, timeout_s or self._timeout_s
            )
        except (DockerException, requests.exceptions.RequestException) as exc:
            raise SandboxError(f"docker sandbox unavailable: {exc}") from exc

    def _create(self) -> Container:
        return self._get_client().containers.create(
            self._image,
            command=["sh", "-c", ENTRYPOINT],
            network_disabled=True,
            read_only=True,
            tmpfs={
                WORKSPACE: f"rw,size=64m,uid={SANDBOX_UID},gid={SANDBOX_UID}",
                "/tmp": "rw,size=32m",
            },
            mem_limit=f"{self._memory_mb}m",
            nano_cpus=1_000_000_000,
            pids_limit=128,
            user=f"{SANDBOX_UID}:{SANDBOX_UID}",
            cap_drop=["ALL"],
            security_opt=["no-new-privileges"],
            environment={
                "HOME": "/tmp",
                "MPLCONFIGDIR": "/tmp/mpl",
                "PYTHONDONTWRITEBYTECODE": "1",
            },
            working_dir=WORKSPACE,
        )

    def _run_sync(self, code: str, inputs: dict[str, str], timeout_s: int) -> SandboxResult:
        container = self._create()
        t0 = time.perf_counter()
        timed_out = False
        try:
            container.start()
            container.put_archive(WORKSPACE, build_input_tar(code, inputs))
            try:
                exit_code = int(container.wait(timeout=timeout_s)["StatusCode"])
            except (requests.exceptions.ReadTimeout, requests.exceptions.ConnectionError):
                timed_out = True
                exit_code = KILLED_EXIT_CODE
                container.kill()
            stdout = container.logs(stdout=True, stderr=False).decode("utf-8", "replace")
            stderr = container.logs(stdout=False, stderr=True).decode("utf-8", "replace")
            artifacts: dict[str, str] = {}
            if not timed_out:
                try:
                    chunks, _ = container.get_archive(f"{WORKSPACE}/{OUT_DIR}")
                    artifacts = extract_artifacts(chunks)
                except DockerException as exc:  # out/ missing if the code died early
                    log.debug("no_artifacts", error=str(exc))
        finally:
            container.remove(force=True)
        return SandboxResult(
            stdout=stdout,
            stderr=stderr,
            exit_code=exit_code,
            artifacts=artifacts,
            elapsed_ms=int((time.perf_counter() - t0) * 1000),
            timed_out=timed_out,
        )
