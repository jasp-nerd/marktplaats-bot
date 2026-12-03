"""Finding AI the user already has on this computer, for the setup wizard.

The wizard shows "Local model" only when Ollama or LM Studio answers, and "Codex CLI" only
when `codex` is installed; with the models already downloaded listed, so nobody has to type
a model name. Each check is a quick request to localhost or one short program run.

Inside Docker, localhost is the container itself: a model server on the computer running
Docker answers at `host.docker.internal` instead (Docker Desktop provides that name; on
Linux the shipped docker-compose.yml maps it to the host). So there it is asked too, and the
address that answered is the one the connection is saved with.
"""

from __future__ import annotations

import asyncio
import shutil

import httpx
from pydantic import BaseModel, ConfigDict

OLLAMA_PORT = 11434
LMSTUDIO_PORT = 1234
# The computer running Docker, as a container reaches it.
DOCKER_HOST = "host.docker.internal"
# Localhost answers in milliseconds or not at all.
PROBE_TIMEOUT_S = 1.5
CODEX_STATUS_TIMEOUT_S = 10.0


class LocalRuntime(BaseModel):
    """A local model server: whether it runs, and the models it has."""

    model_config = ConfigDict(frozen=True)

    preset_id: str
    running: bool
    models: tuple[str, ...] = ()
    # The OpenAI-compatible address to save the connection with, when it runs.
    base_url: str | None = None


class CodexStatus(BaseModel):
    model_config = ConfigDict(frozen=True)

    installed: bool
    logged_in: bool


async def _get_json(http: httpx.AsyncClient, url: str) -> object | None:
    try:
        response = await http.get(url, timeout=PROBE_TIMEOUT_S)
        response.raise_for_status()
        answer: object = response.json()
        return answer
    except (httpx.HTTPError, ValueError):
        # Not running, or something else on that port: either way, not a model server.
        return None


def hosts(*, container: bool) -> tuple[str, ...]:
    """Where to look for a local model server, nearest first."""
    return ("localhost", DOCKER_HOST) if container else ("localhost",)


async def ollama(http: httpx.AsyncClient, hosts: tuple[str, ...] = ("localhost",)) -> LocalRuntime:
    """Ollama's own model list (`/api/tags`), which also says it is running."""
    for host in hosts:
        answer = await _get_json(http, f"http://{host}:{OLLAMA_PORT}/api/tags")
        if isinstance(answer, dict):
            models = tuple(
                str(row["name"]) for row in answer.get("models") or [] if isinstance(row, dict)
            )
            base_url = f"http://{host}:{OLLAMA_PORT}/v1"
            return LocalRuntime(preset_id="ollama", running=True, models=models, base_url=base_url)
    return LocalRuntime(preset_id="ollama", running=False)


async def lmstudio(
    http: httpx.AsyncClient, hosts: tuple[str, ...] = ("localhost",)
) -> LocalRuntime:
    """LM Studio's server, through its OpenAI-compatible `/v1/models`."""
    for host in hosts:
        base_url = f"http://{host}:{LMSTUDIO_PORT}/v1"
        answer = await _get_json(http, f"{base_url}/models")
        if isinstance(answer, dict):
            models = tuple(
                str(row["id"]) for row in answer.get("data") or [] if isinstance(row, dict)
            )
            return LocalRuntime(
                preset_id="lmstudio", running=True, models=models, base_url=base_url
            )
    return LocalRuntime(preset_id="lmstudio", running=False)


async def codex() -> CodexStatus:
    """Whether `codex` is on PATH, and `codex login status` says it is signed in."""
    if shutil.which("codex") is None:
        return CodexStatus(installed=False, logged_in=False)
    process = await asyncio.create_subprocess_exec(
        "codex",
        "login",
        "status",
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(CODEX_STATUS_TIMEOUT_S):
            code = await process.wait()
    except TimeoutError:
        process.kill()
        await process.wait()
        return CodexStatus(installed=True, logged_in=False)
    return CodexStatus(installed=True, logged_in=code == 0)
