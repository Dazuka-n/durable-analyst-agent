"""Docker sandbox against a real daemon. Skips when docker or the sandbox image is unavailable."""

import base64
from collections.abc import Iterator
from pathlib import Path

import pytest

from durable_analyst.adapters.sandbox_docker import DockerSandbox

pytestmark = pytest.mark.integration

IMAGE = "durable-analyst-sandbox:test"
DOCKERFILE_DIR = Path(__file__).resolve().parents[2] / "infra" / "docker" / "sandbox"


@pytest.fixture(scope="module")
def image() -> Iterator[str]:
    try:
        import docker
        from docker.errors import DockerException

        client = docker.from_env()
        client.ping()
    except Exception as exc:  # docker not installed / daemon down
        pytest.skip(f"docker unavailable: {exc}")
    if not (DOCKERFILE_DIR / "Dockerfile").is_file():
        pytest.skip(f"no sandbox Dockerfile at {DOCKERFILE_DIR}")
    try:
        client.images.build(path=str(DOCKERFILE_DIR), tag=IMAGE, rm=True)
    except DockerException as exc:
        pytest.skip(f"could not build sandbox image: {exc}")
    yield IMAGE


@pytest.fixture
def sandbox(image: str) -> DockerSandbox:
    return DockerSandbox(image, timeout_s=20, memory_mb=256)


@pytest.mark.asyncio
async def test_runs_python_and_captures_stdout(sandbox: DockerSandbox) -> None:
    result = await sandbox.run("print(1+1)", {}, timeout_s=20)
    assert result.exit_code == 0, result.stderr
    assert result.stdout.strip() == "2"
    assert not result.timed_out


@pytest.mark.asyncio
async def test_timeout_kills_infinite_loop(sandbox: DockerSandbox) -> None:
    result = await sandbox.run("while True: pass", {}, timeout_s=3)
    assert result.timed_out
    assert result.exit_code != 0


@pytest.mark.asyncio
async def test_network_is_disabled(sandbox: DockerSandbox) -> None:
    code = (
        "import urllib.request\n"
        "try:\n"
        "    urllib.request.urlopen('http://example.com', timeout=3)\n"
        "    print('reached')\n"
        "except Exception as e:\n"
        "    print('blocked', type(e).__name__)\n"
    )
    result = await sandbox.run(code, {}, timeout_s=20)
    assert result.exit_code == 0, result.stderr
    assert result.stdout.startswith("blocked")


@pytest.mark.asyncio
async def test_inputs_and_artifacts_round_trip(sandbox: DockerSandbox) -> None:
    code = (
        "import json\n"
        "d = json.load(open('/workspace/data.json'))\n"
        "open('/workspace/out/total.txt', 'w').write(str(sum(r[0] for r in d['rows'])))\n"
    )
    inputs = {"data.json": '{"columns": ["n"], "rows": [[1], [2], [3]]}'}
    result = await sandbox.run(code, inputs, timeout_s=20)
    assert result.exit_code == 0, result.stderr
    assert base64.b64decode(result.artifacts["total.txt"]) == b"6"
