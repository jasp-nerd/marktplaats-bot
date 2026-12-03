"""Talking to a model: one Chat Completions client, plus two that run a local program.

`ChatProvider` covers OpenRouter, OpenAI, Gemini, Groq, Ollama, LM Studio and llama.cpp:
they all take the same request, so the differences are a few switches in `AiConfig`
(structured-output mode, photos as URL or base64, extra body fields).

Structured output is asked for as a strict JSON schema first. Some endpoints (older local
servers, Groq's vision model) turn `json_schema` away with a 400; the client then steps
down to `json_object`, then to the schema written into the prompt, and remembers the step
so later calls do not pay for the refusal again. Whatever mode answered, the reply is
parsed leniently (code fences and chatter around the JSON are common in the lower modes)
and validated by the caller.

Retries cover exactly two transient conditions: the provider is overloaded (429, 5xx), or
the connection dropped. Anything else, such as a wrong key or an unknown model, is reported
at once as an `AiError` with a code the dashboard can explain.

`CodexCliProvider` and `CommandProvider` run the user's own installed CLI with the prompt on
stdin. They take 6 to 20 s a listing and draw on the user's plan, so they are marked slow:
the service runs one at a time.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import re
import shlex
import shutil
import tempfile
import time
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

import httpx

from marktplaats_monitor.ai.config import AiConfig, StructuredMode
from marktplaats_monitor.log import get_logger

log = get_logger(__name__)

ErrorCode = Literal[
    "auth",  # key missing, wrong or revoked
    "no_credit",  # the account or key is out of credit (OpenRouter 402)
    "model",  # the model does not exist here, or cannot do what we ask
    "rate_limited",  # still 429 after retrying
    "unreachable",  # network error or 5xx after retrying, or a local server not running
    "timeout",
    "rejected",  # any other refusal of the request
    "bad_output",  # the reply was not the JSON we asked for
    "not_installed",  # the CLI or command is not on this computer
    "budget",  # today's AI budget is used up
]

# Sent to OpenRouter so usage shows under this app. Localhost apps need the title header
# to be attributed at all (openrouter.ai/docs/app-attribution).
APP_URL = "https://github.com/jasp-nerd/marktplaats-monitor"
APP_TITLE = "Marktplaats monitor"

RETRIES = 2
RETRY_BASE_S = 1.0
RETRY_MAX_S = 8.0
_RETRY_STATUS = frozenset({429, 500, 502, 503, 504, 529})
_DOWNGRADE: dict[StructuredMode, StructuredMode] = {
    "json_schema": "json_object",
    "json_object": "prompt",
}
# Marktplaats photo sizes are a rule suffix: $_83 is 358 px, enough to see condition and
# components at a third of the tokens of the $_85 alert size.
_PHOTO_RULE = re.compile(r"\$_(?:\d+|#)\.jpg")
VISION_RULE = "$_83.jpg"
MAX_PHOTOS = 3
# What a command or CLI may print before we stop reading: a verdict is a few KB.
_MAX_OUTPUT = 1_000_000


class AiError(Exception):
    """The model could not give an answer. `code` says why, in a form the UI translates."""

    def __init__(self, code: ErrorCode, detail: str = "", *, cost_usd: float | None = None) -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code: ErrorCode = code
        self.detail = detail
        # What the failed call cost anyway, when the provider said: a reply we cannot
        # read was still paid for.
        self.cost_usd = cost_usd


@dataclass(frozen=True)
class Prompt:
    """One question: instructions, the listing as text, its photos and the answer's shape."""

    system: str
    user: str
    schema: dict[str, Any]
    schema_name: str
    photo_urls: tuple[str, ...] = ()
    max_tokens: int = 1500


@dataclass(frozen=True)
class Answer:
    """The parsed JSON reply and what it cost."""

    content: dict[str, Any]
    model: str
    cost_usd: float | None
    ms: int


class Provider(Protocol):
    """What judge.py needs from any of the three ways to reach a model."""

    slow: bool

    async def complete(self, prompt: Prompt) -> Answer: ...


def vision_url(url: str) -> str:
    """The 358 px version of a Marktplaats photo; other addresses pass through untouched."""
    return _PHOTO_RULE.sub(VISION_RULE, url) if url.startswith("http") else url


def parse_json(text: str) -> dict[str, Any]:
    """The JSON object in a model's reply, tolerating code fences and words around it.

    Only needed for the json_object and prompt modes and the CLIs; strict-schema replies are
    plain JSON and take the first branch.
    """
    text = text.strip()
    with contextlib.suppress(ValueError):
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        with contextlib.suppress(ValueError):
            parsed = json.loads(text[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
    raise AiError("bad_output", text[:200])


def schema_instruction(schema: dict[str, Any]) -> str:
    """The schema spelled out, for endpoints and programs that cannot be given it directly."""
    return (
        "Answer with one JSON object only, no other text, matching this JSON schema:\n"
        + json.dumps(schema, ensure_ascii=False)
    )


def _error_for(status: int, text: str) -> AiError:
    lowered = text.lower()
    if status in {HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN}:
        return AiError("auth", text[:200])
    if status == HTTPStatus.PAYMENT_REQUIRED:  # OpenRouter: out of credit
        return AiError("no_credit", text[:200])
    if status == HTTPStatus.NOT_FOUND or ("model" in lowered and "not found" in lowered):
        return AiError("model", text[:200])
    if status == HTTPStatus.TOO_MANY_REQUESTS:
        return AiError("rate_limited", text[:200])
    if status >= HTTPStatus.INTERNAL_SERVER_ERROR:
        return AiError("unreachable", f"HTTP {status}")
    return AiError("rejected", f"HTTP {status}: {text[:200]}")


def _refuses_format(status: int, text: str) -> bool:
    """Whether an error is the endpoint turning away our response_format, not anything else.

    OpenRouter answers 404 "no endpoints found that can handle the requested parameters"
    when `require_parameters` finds no provider with structured output for the model.
    """
    lowered = text.lower()
    return status in {400, 404, 422} and any(
        word in lowered for word in ("response_format", "json_schema", "structured", "parameters")
    )


def _retry_after(response: httpx.Response, attempt: int) -> float:
    """Honour Retry-After when the provider sends one (in seconds), else back off doubling."""
    header = response.headers.get("retry-after", "")
    with contextlib.suppress(ValueError):
        return min(max(float(header), 0.0), RETRY_MAX_S)
    return min(RETRY_BASE_S * 2.0**attempt, RETRY_MAX_S)


class ChatProvider:
    """Any OpenAI-compatible Chat Completions endpoint."""

    slow = False

    def __init__(self, cfg: AiConfig, http: httpx.AsyncClient, *, slow: bool = False) -> None:
        self._cfg = cfg
        self._http = http
        self._base = cfg.base_url.rstrip("/")
        # Starts at what the config asks for; steps down for good if the endpoint refuses.
        self.mode: StructuredMode = cfg.structured
        self.slow = slow

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", **self._cfg.headers}
        if self._cfg.api_key is not None:
            headers["Authorization"] = f"Bearer {self._cfg.api_key.get_secret_value()}"
        if self._cfg.provider == "openrouter":
            headers |= {
                "HTTP-Referer": APP_URL,
                "X-OpenRouter-Title": APP_TITLE,
                "X-Title": APP_TITLE,
            }
        return headers

    async def _image_part(self, url: str) -> dict[str, Any]:
        if self._cfg.image_mode == "url":
            return {"type": "image_url", "image_url": {"url": url}}
        try:
            response = await self._http.get(url, timeout=10.0)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise AiError("unreachable", f"photo download failed: {exc}") from exc
        kind = response.headers.get("content-type", "image/jpeg").split(";")[0]
        data = base64.b64encode(response.content).decode()
        return {"type": "image_url", "image_url": {"url": f"data:{kind};base64,{data}"}}

    async def body(self, prompt: Prompt, mode: StructuredMode) -> dict[str, Any]:
        """The request body for one call in the given structured-output mode."""
        system = prompt.system
        if mode != "json_schema":
            system = f"{system}\n\n{schema_instruction(prompt.schema)}"
        content: list[dict[str, Any]] = [{"type": "text", "text": prompt.user}]
        for url in prompt.photo_urls[:MAX_PHOTOS]:
            content.append(await self._image_part(url))
        body: dict[str, Any] = {
            "model": self._cfg.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": content},
            ],
            "max_tokens": prompt.max_tokens,
        }
        if mode == "json_schema":
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": prompt.schema_name,
                    "strict": True,
                    "schema": prompt.schema,
                },
            }
        elif mode == "json_object":
            body["response_format"] = {"type": "json_object"}
        if self._cfg.provider == "openrouter":
            # Haiku 5.5 thinks by default: +1-4 s and more tokens for no better verdicts once
            # the schema makes it check each requirement first (C-ai §3a).
            body["reasoning"] = {"enabled": False}
            routing: dict[str, Any] = {"require_parameters": mode == "json_schema"}
            if self._cfg.deny_data_collection:
                routing["data_collection"] = "deny"
            body["provider"] = routing
        return body | self._cfg.extra_body

    async def _post(self, body: dict[str, Any]) -> httpx.Response:
        """POST with retries for overload and dropped connections only."""
        url = f"{self._base}/chat/completions"
        for attempt in range(RETRIES + 1):
            last = attempt == RETRIES
            try:
                response = await self._http.post(
                    url, json=body, headers=self._headers(), timeout=self._cfg.timeout_s
                )
            except httpx.TimeoutException as exc:
                raise AiError("timeout", str(exc)) from exc
            except httpx.TransportError as exc:
                if last:
                    raise AiError("unreachable", str(exc)) from exc
                log.info("ai.retrying", reason="network", attempt=attempt + 1)
                await asyncio.sleep(RETRY_BASE_S * 2.0**attempt)
                continue
            if response.status_code in _RETRY_STATUS and not last:
                delay = _retry_after(response, attempt)
                log.info("ai.retrying", status=response.status_code, attempt=attempt + 1)
                await asyncio.sleep(delay)
                continue
            return response
        raise AssertionError("unreachable: the last attempt always returns or raises")

    async def complete(self, prompt: Prompt) -> Answer:
        started = time.monotonic()
        while True:
            response = await self._post(await self.body(prompt, self.mode))
            if response.is_success:
                break
            if self.mode in _DOWNGRADE and _refuses_format(response.status_code, response.text):
                log.info("ai.structured_downgraded", old=self.mode, new=_DOWNGRADE[self.mode])
                self.mode = _DOWNGRADE[self.mode]
                continue
            raise _error_for(response.status_code, response.text)
        try:
            payload = response.json()
            message = payload["choices"][0]["message"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise AiError("bad_output", response.text[:200]) from exc
        # OpenRouter puts the error of a failed upstream call inside a 200 sometimes.
        if isinstance(payload.get("error"), dict):
            raise AiError("rejected", str(payload["error"].get("message", ""))[:200])
        usage = payload.get("usage") or {}
        cost = usage.get("cost")
        cost_usd = float(cost) if isinstance(cost, int | float) else None
        try:
            content = parse_json(message.get("content") or "")
        except AiError as exc:
            raise AiError(exc.code, exc.detail, cost_usd=cost_usd) from exc
        return Answer(
            content=content,
            model=str(payload.get("model") or self._cfg.model),
            cost_usd=cost_usd,
            ms=int((time.monotonic() - started) * 1000),
        )

    async def list_models(self) -> list[str]:
        """Model ids from the endpoint's `/models` (OpenRouter, OpenAI, LM Studio, Ollama)."""
        try:
            response = await self._http.get(
                f"{self._base}/models", headers=self._headers(), timeout=10.0
            )
        except httpx.HTTPError as exc:
            raise AiError("unreachable", str(exc)) from exc
        if not response.is_success:
            raise _error_for(response.status_code, response.text)
        try:
            rows = response.json()["data"]
            return sorted(str(row["id"]) for row in rows)
        except (ValueError, KeyError, TypeError) as exc:
            raise AiError("bad_output", response.text[:200]) from exc


async def run_program(argv: list[str], stdin: str, *, timeout_s: float, cwd: Path) -> str:
    """Run a program without a shell, feed it stdin, return its stdout.

    The process is killed on timeout or cancellation so a hung CLI never outlives the call.
    """
    if shutil.which(argv[0]) is None:
        raise AiError("not_installed", argv[0])
    process = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=cwd,
    )
    try:
        async with asyncio.timeout(timeout_s):
            stdout, stderr = await process.communicate(stdin.encode())
    except TimeoutError as exc:
        raise AiError("timeout", f"{argv[0]} took longer than {timeout_s:.0f} s") from exc
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    if process.returncode != 0:
        tail = stderr.decode(errors="replace").strip()[-300:]
        raise AiError("rejected", f"{argv[0]} exited with {process.returncode}: {tail}")
    return stdout[:_MAX_OUTPUT].decode(errors="replace")


async def _download_photos(
    http: httpx.AsyncClient, urls: tuple[str, ...], folder: Path
) -> list[Path]:
    """Save photos for a CLI that takes image files, not addresses."""
    paths: list[Path] = []
    for index, url in enumerate(urls[:MAX_PHOTOS]):
        try:
            response = await http.get(url, timeout=10.0)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise AiError("unreachable", f"photo download failed: {exc}") from exc
        path = folder / f"photo{index}.jpg"
        await asyncio.to_thread(path.write_bytes, response.content)
        paths.append(path)
    return paths


class CodexCliProvider:
    """The user's own `codex exec`, signed in to their ChatGPT plan.

    Measured at about 18 s and 23k-50k plan tokens per listing, so the wizard offers it for
    building searches and low volumes, not as the per-listing default. Small models are
    refused on a ChatGPT login, so the model is left to Codex unless the user picks one.
    """

    slow = True

    def __init__(self, cfg: AiConfig, http: httpx.AsyncClient) -> None:
        self._cfg = cfg
        self._http = http

    def argv(self, schema_file: Path, out_file: Path, photos: list[Path]) -> list[str]:
        """The command line; the prompt goes on stdin (no PROMPT argument means stdin)."""
        argv = [
            "codex",
            "exec",
            "--skip-git-repo-check",
            "--ephemeral",
            "--ignore-user-config",
            "--sandbox",
            "read-only",
            "--color",
            "never",
            "--output-schema",
            str(schema_file),
            "--output-last-message",
            str(out_file),
        ]
        if self._cfg.model:
            argv += ["--model", self._cfg.model]
        for photo in photos:
            argv.append(f"--image={photo}")
        return argv

    async def complete(self, prompt: Prompt) -> Answer:
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="mm-codex-") as tmp:
            folder = Path(tmp)
            schema_file = folder / "schema.json"
            out_file = folder / "answer.json"
            await asyncio.to_thread(schema_file.write_text, json.dumps(prompt.schema))
            photos = await _download_photos(self._http, prompt.photo_urls, folder)
            await run_program(
                self.argv(schema_file, out_file, photos),
                f"{prompt.system}\n\n{prompt.user}",
                timeout_s=self._cfg.timeout_s,
                cwd=folder,
            )
            try:
                text = await asyncio.to_thread(out_file.read_text)
            except OSError as exc:
                raise AiError("bad_output", "codex wrote no answer") from exc
        return Answer(
            content=parse_json(text),
            model=self._cfg.model or "codex",
            cost_usd=None,
            ms=int((time.monotonic() - started) * 1000),
        )


def unwrap_command_output(stdout: str) -> tuple[dict[str, Any], float | None]:
    """The answer inside a command's stdout, and the cost if the command reports one.

    `claude -p --output-format json` wraps it: `structured_output` (with --json-schema) or
    `result` (text), with `total_cost_usd` beside it. Anything else is taken as the answer.
    """
    outer = parse_json(stdout)
    cost = outer.get("total_cost_usd")
    cost_usd = float(cost) if isinstance(cost, int | float) else None
    if isinstance(outer.get("structured_output"), dict):
        return outer["structured_output"], cost_usd
    if isinstance(outer.get("result"), str) and "type" in outer:
        try:
            return parse_json(outer["result"]), cost_usd
        except AiError as exc:
            raise AiError(exc.code, exc.detail, cost_usd=cost_usd) from exc
    return outer, cost_usd


class CommandProvider:
    """A command line the user configured: prompt on stdin, JSON on stdout.

    For people who already run a model CLI of their own. The schema is always written into
    the prompt too, because we cannot know whether the command passes it on.
    """

    slow = True

    def __init__(self, cfg: AiConfig) -> None:
        self._cfg = cfg

    def argv(self, schema: dict[str, Any], schema_file: Path) -> list[str]:
        """The configured line split like a shell would, placeholders filled per argument."""
        values = {
            "{schema_file}": str(schema_file),
            "{schema}": json.dumps(schema),
            "{model}": self._cfg.model,
        }
        argv = []
        for part in shlex.split(self._cfg.command or ""):
            for placeholder, value in values.items():
                part = part.replace(placeholder, value)  # noqa: PLW2901
            argv.append(part)
        return argv

    async def complete(self, prompt: Prompt) -> Answer:
        if not (self._cfg.command or "").strip():
            raise AiError("not_installed", "no command configured")
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="mm-command-") as tmp:
            folder = Path(tmp)
            schema_file = folder / "schema.json"
            await asyncio.to_thread(schema_file.write_text, json.dumps(prompt.schema))
            stdout = await run_program(
                self.argv(prompt.schema, schema_file),
                f"{prompt.system}\n\n{schema_instruction(prompt.schema)}\n\n{prompt.user}",
                timeout_s=self._cfg.timeout_s,
                cwd=folder,
            )
        content, cost = unwrap_command_output(stdout)
        return Answer(
            content=content,
            model=self._cfg.model or "command",
            cost_usd=cost,
            ms=int((time.monotonic() - started) * 1000),
        )


def _on_this_computer(base_url: str) -> bool:
    return (urlsplit(base_url).hostname or "") in {"localhost", "127.0.0.1", "::1"}


def make_provider(cfg: AiConfig, http: httpx.AsyncClient) -> Provider:
    """The provider for a config.

    A model served from this computer (Ollama, LM Studio, llama.cpp) is slow like the CLIs:
    one listing at a time is all a laptop can do anyway.
    """
    match cfg.provider:
        case "openrouter" | "openai_compatible":
            return ChatProvider(cfg, http, slow=_on_this_computer(cfg.base_url))
        case "codex_cli":
            return CodexCliProvider(cfg, http)
        case "command":
            return CommandProvider(cfg)
