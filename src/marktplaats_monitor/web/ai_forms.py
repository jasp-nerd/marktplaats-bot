"""The AI connection card, shared by setup step 4 and Settings: what it offers, and what
saving or testing what someone picked means.

Offered in research C's order (partials/ai_providers.html): OpenRouter in one click, the
person's ChatGPT plan through their own Codex CLI (only when it is installed and signed
in), a local model (only when Ollama or LM Studio answers), a pasted API key, and a custom
command under Advanced. A saved key is never sent back into the page: an empty key field
keeps it.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from typing import Any, Final
from urllib.parse import quote, urlsplit

from marktplaats_monitor.ai import detect
from marktplaats_monitor.ai.budget import MemorySpendStore
from marktplaats_monitor.ai.config import COMMAND_EXAMPLES, AiConfig, preset
from marktplaats_monitor.ai.service import AiService
from marktplaats_monitor.config import in_container
from marktplaats_monitor.i18n import Language, t
from marktplaats_monitor.web.core import WebContext

# The presets that take a pasted key, in the order the card lists them. "custom" is any
# other OpenAI-compatible address, where the key may be left out.
KEY_PRESETS: Final = ("openrouter", "openai", "gemini", "groq", "custom")
# Looking for Codex, Ollama and LM Studio takes up to a few seconds; once a minute is enough.
DETECT_EVERY_S: Final = 60.0
_KEY_HINT_EDGE: Final = 4
_MIN_HINTED_KEY: Final = 12

_detected: tuple[float, dict[str, Any]] | None = None


def key_hint(cfg: AiConfig | None) -> str | None:
    """A saved key as "sk-or-...a1f2": enough to recognise, never enough to use."""
    if cfg is None or cfg.api_key is None:
        return None
    key = cfg.api_key.get_secret_value()
    if len(key) < _MIN_HINTED_KEY:
        return "..."
    dash = key.find("-", 3)
    head = key[: dash + 1] if key.startswith("sk-") and dash > 0 else key[:_KEY_HINT_EDGE]
    return f"{head}...{key[-_KEY_HINT_EDGE:]}"


async def detected(context: WebContext) -> dict[str, Any]:
    """Which local options this computer has: Codex signed in, Ollama or LM Studio running
    (on this computer, or from inside Docker on the one running it), and the address each
    local server answered on (`ollama_url`, `lmstudio_url`)."""
    global _detected  # noqa: PLW0603 - one answer for every page for a minute
    if _detected is not None and time.monotonic() - _detected[0] < DETECT_EVERY_S:
        return _detected[1]
    assert context.http is not None  # opened by the app's lifespan
    hosts = detect.hosts(container=in_container())
    codex, ollama, lmstudio = await asyncio.gather(
        detect.codex(), detect.ollama(context.http, hosts), detect.lmstudio(context.http, hosts)
    )
    found = {
        "codex": codex.installed and codex.logged_in,
        "ollama": list(ollama.models) if ollama.running else None,
        "lmstudio": list(lmstudio.models) if lmstudio.running else None,
        "ollama_url": ollama.base_url,
        "lmstudio_url": lmstudio.base_url,
    }
    _detected = (time.monotonic(), found)
    return found


def preset_label(preset_id: str) -> str:
    """A preset as people know it ("OpenRouter", "Ollama")."""
    try:
        return preset(preset_id).label
    except KeyError:
        return preset_id


async def providers(
    context: WebContext,
    *,
    next_url: str,
    form: Mapping[str, Any] | None = None,
    errors: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Everything partials/ai_providers.html takes."""
    hub = context.ai
    cfg = await hub.config() if hub is not None else None
    chosen = hub.preset if hub is not None else None
    label = preset_label(chosen) if chosen else None
    return {
        "ai": {
            "connected": cfg is not None,
            "preset": ("key" if chosen in KEY_PRESETS and chosen != "openrouter" else chosen),
            "key_preset": chosen if chosen in KEY_PRESETS else None,
            "label": label,
            "model": cfg.model if cfg else None,
            "key_hint": key_hint(cfg),
            "base_url": cfg.base_url if cfg and chosen == "custom" else None,
        },
        "detected": await detected(context),
        "key_presets": [
            {
                "id": p.id,
                "label": p.label,
                "key_url": p.key_url,
                "default_model": p.default_model,
            }
            for p in (preset(pid) for pid in KEY_PRESETS)
        ],
        "openrouter_url": f"/ai/openrouter/start?next={quote(next_url, safe='/')}",
        "command_example": COMMAND_EXAMPLES["codex"],
        "form": {k: v for k, v in form.items() if k != "api_key"} if form else None,
        "errors": dict(errors) if errors else None,
    }


def _text(form: Mapping[str, Any], key: str) -> str:
    value = form.get(key)
    return value.strip() if isinstance(value, str) else ""


class ChoiceError(ValueError):
    """What someone picked cannot be saved; `field` is the box to show it under."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field
        self.message = message


async def config_from(
    context: WebContext, form: Mapping[str, Any], language: Language, *, commands_allowed: bool
) -> tuple[AiConfig, str] | None:
    """The connection a filled-in card describes, and its preset id.

    None when it describes what is already saved (OpenRouter, connected before), so there
    is nothing to change. Raises ChoiceError naming the field to fix. A custom command is
    run by the app, so it is only taken when `commands_allowed` (security.may_set_command).
    """
    choice = _text(form, "preset")
    saved = await context.ai.config() if context.ai is not None else None
    saved_preset = context.ai.preset if context.ai is not None else None
    match choice:
        case "openrouter":
            if saved is not None and saved_preset == "openrouter":
                return None
            raise ChoiceError("preset", t("web.ai.error.connect_first", language))
        case "codex_cli":
            return preset("codex_cli").config(), "codex_cli"
        case "ollama" | "lmstudio":
            return await _local_config(context, form, choice, language), choice
        case "key":
            return _key_config(form, saved, saved_preset, language)
        case "command":
            if not commands_allowed:
                raise ChoiceError("command", t("web.ai.error.command_here_only", language))
            command = _text(form, "command")
            if not command:
                raise ChoiceError("command", t("web.ai.error.command_missing", language))
            cfg = preset("command").config().model_copy(update={"command": command})
            return cfg, "command"
        case _:
            raise ChoiceError("preset", t("web.ai.error.pick", language))


async def _local_config(
    context: WebContext, form: Mapping[str, Any], choice: str, language: Language
) -> AiConfig:
    """Ollama or LM Studio, at the address it answered on: localhost, or the computer
    running Docker when we run in a container."""
    model = _text(form, "local_model")
    if not model:
        raise ChoiceError("local_model", t("web.ai.no_models", language))
    cfg = preset(choice).config(model=model)
    if found_at := (await detected(context)).get(f"{choice}_url"):
        cfg = cfg.model_copy(update={"base_url": found_at})
    return cfg


def _key_config(
    form: Mapping[str, Any], saved: AiConfig | None, saved_preset: str | None, language: Language
) -> tuple[AiConfig, str]:
    """A pasted key for one of KEY_PRESETS. An empty key field keeps the saved key."""
    key_preset = _text(form, "key_preset") or "openrouter"
    if key_preset not in KEY_PRESETS:
        raise ChoiceError("key_preset", t("web.ai.error.service", language))
    if key_preset == "custom":
        return _custom_config(form, saved, saved_preset, language), key_preset
    key = _text(form, "api_key")
    if not key and saved is not None and saved_preset == key_preset and saved.api_key:
        key = saved.api_key.get_secret_value()
    if not key:
        raise ChoiceError("api_key", t("web.ai.error.key_missing", language))
    model = _text(form, "model") or None
    return preset(key_preset).config(api_key=key, model=model), key_preset


def _custom_config(
    form: Mapping[str, Any], saved: AiConfig | None, saved_preset: str | None, language: Language
) -> AiConfig:
    """Another OpenAI-compatible service: its address, its model, and a key if it wants one.

    A saved key is kept only for the same address: it must never go to another server.
    """
    base_url = _text(form, "base_url").rstrip("/")
    parts = urlsplit(base_url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ChoiceError("base_url", t("web.ai.error.base_url", language))
    model = _text(form, "model")
    if not model:
        raise ChoiceError("model", t("web.ai.error.model_missing", language))
    key = _text(form, "api_key") or None
    if (
        key is None
        and saved is not None
        and saved_preset == "custom"
        and saved.base_url == base_url
        and saved.api_key
    ):
        key = saved.api_key.get_secret_value()
    cfg = preset("custom").config(api_key=key, model=model)
    return cfg.model_copy(update={"base_url": base_url})


async def save(
    context: WebContext, form: Mapping[str, Any], language: Language, *, commands_allowed: bool
) -> dict[str, str] | None:
    """Save what the card says. Returns {field: message} when it cannot be saved."""
    assert context.ai is not None  # the app always has a hub; a test may leave it out
    try:
        chosen = await config_from(context, form, language, commands_allowed=commands_allowed)
    except ChoiceError as exc:
        return {exc.field: exc.message}
    if chosen is not None:
        await keep(context, *chosen)
    return None


async def keep(context: WebContext, cfg: AiConfig, preset_id: str) -> None:
    """Save a connection. The daily limit someone set stays when they switch provider."""
    assert context.ai is not None
    saved = await context.ai.config()
    if saved is not None:
        cfg = cfg.model_copy(update={"daily_budget_usd": saved.daily_budget_usd})
    await context.ai.save(cfg, preset=preset_id)


async def test(
    context: WebContext, form: Mapping[str, Any], language: Language, *, commands_allowed: bool
) -> tuple[bool, str]:
    """Try the connection the card describes (or the saved one) with one tiny question."""
    assert context.http is not None and context.ai is not None
    try:
        chosen = (
            await config_from(context, form, language, commands_allowed=commands_allowed)
            if _text(form, "preset")
            else None
        )
    except ChoiceError as exc:
        return False, exc.message
    if chosen is None:
        service = context.ai.service
        if service is None:
            return False, t("web.ai.error.pick", language)
    else:
        service = AiService(chosen[0], context.http, language=language, spend=MemorySpendStore())
    result = await service.test_connection()
    if result.ok:
        return True, t("web.ai.test_ok", language, model=result.model or "", ms=result.ms or 0)
    return False, t(f"web.ai.error.{result.code or 'rejected'}", language)
