"""Finding AI the user already has on this computer, for the setup wizard.

The wizard shows "Local model" only when Ollama or LM Studio answers, and "Codex CLI" only
when `codex` is installed; with the models already downloaded listed, so nobody has to type
a model name. Each check is a quick request to localhost or one short program run.
"""

from __future__ import annotations

import asyncio
import shutil

import httpx
from pydantic import BaseModel, ConfigDict

OLLAMA_URL = "http://localhost:11434"
LMSTUDIO_URL = "http://localhost:1234/v1"
# Localhost answers in milliseconds or not at all.
PROBE_TIMEOUT_S = 1.5
CODEX_STATUS_TIMEOUT_S = 10.0


class LocalRuntime(BaseModel):
    """A local model server: whether it runs, and the models it has."""

    model_config = ConfigDict(frozen=True)

    preset_id: str
    running: bool
    models: tuple[str, ...] = ()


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


async def ollama(http: httpx.AsyncClient, base_url: str = OLLAMA_URL) -> LocalRuntime:
    """Ollama's own model list (`/api/tags`), which also says it is running."""
    answer = await _get_json(http, f"{base_url.rstrip('/')}/api/tags")
    if not isinstance(answer, dict):
        return LocalRuntime(preset_id="ollama", running=False)
    models = tuple(str(row["name"]) for row in answer.get("models") or [] if isinstance(row, dict))
    return LocalRuntime(preset_id="ollama", running=True, models=models)


async def lmstudio(http: httpx.AsyncClient, base_url: str = LMSTUDIO_URL) -> LocalRuntime:
    """LM Studio's server, through its OpenAI-compatible `/v1/models`."""
    answer = await _get_json(http, f"{base_url.rstrip('/')}/models")
    if not isinstance(answer, dict):
        return LocalRuntime(preset_id="lmstudio", running=False)
    models = tuple(str(row["id"]) for row in answer.get("data") or [] if isinstance(row, dict))
    return LocalRuntime(preset_id="lmstudio", running=True, models=models)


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
