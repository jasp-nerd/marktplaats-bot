"""How to reach a model, and the ready-made choices the setup wizard offers.

One shape covers every provider: almost everything speaks OpenAI's Chat Completions, so a
base URL, a key and a model name are the whole connection. The two exceptions run a program
the user installed themselves: `codex exec` (their own ChatGPT plan) and a custom command
(for example their own `claude -p`). We never sign in to anything on the user's behalf except
OpenRouter's documented OAuth flow, and never read another program's credentials.

The daily budget counts the cost the provider reports with each answer. OpenRouter reports
it; OpenAI, Gemini and Groq do not, and local models cost nothing. For a monthly ceiling the
key's own credit limit is the real guard: OpenRouter's OAuth flow sets one on the key itself
(`key_limit_usd` remembers what was chosen, so the dashboard can show it).
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr

ProviderKind = Literal["openrouter", "openai_compatible", "codex_cli", "command"]

# How to ask for JSON. Strict schema where the endpoint supports it; the client steps down by
# itself when an endpoint turns the schema away (see providers.py).
StructuredMode = Literal["json_schema", "json_object", "prompt"]

# Photos go as their CDN address, or are downloaded and inlined for runtimes (Ollama, LM
# Studio, Gemini) that only take base64 data.
ImageMode = Literal["url", "base64"]

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_MODEL = "anthropic/claude-haiku-5.5"


class AiConfig(BaseModel):
    """One AI connection, as the dashboard saves it."""

    model_config = ConfigDict(frozen=True)

    provider: ProviderKind = "openrouter"
    base_url: str = OPENROUTER_BASE_URL
    api_key: SecretStr | None = None
    model: str = DEFAULT_MODEL
    # Sent with every request, for gateways that need their own header.
    headers: dict[str, str] = {}
    # Merged into every request body, for per-provider switches such as OpenAI's
    # `reasoning_effort: minimal`, without which gpt-5-nano spends its whole answer thinking.
    extra_body: dict[str, Any] = {}
    structured: StructuredMode = "json_schema"
    image_mode: ImageMode = "url"
    # The whole judgement, retries included. Haiku answers in about 4 s; local models on a
    # laptop and the CLIs need far longer, so their presets raise it.
    timeout_s: float = Field(default=15.0, gt=0, le=600)
    # Stop asking once today's reported spend reaches this; None means no daily limit.
    daily_budget_usd: float | None = Field(default=0.50, ge=0)
    # The credit limit put on an OpenRouter key when it was made through OAuth, for display.
    key_limit_usd: float | None = None
    # OpenRouter only: route to providers that do not store or train on prompts.
    deny_data_collection: bool = True
    # Command provider only. Split like a shell line (no shell runs it); `{schema_file}`,
    # `{schema}` and `{model}` are filled in per argument. The prompt arrives on stdin.
    command: str | None = None


class Preset(BaseModel):
    """A provider the wizard can offer with one click, and what to prefill."""

    model_config = ConfigDict(frozen=True)

    id: str
    label: str
    provider: ProviderKind
    base_url: str = ""
    needs_key: bool
    key_url: str | None = None
    default_model: str
    supports_vision: bool
    structured: StructuredMode = "json_schema"
    image_mode: ImageMode = "url"
    extra_body: dict[str, Any] = {}
    timeout_s: float = 15.0
    # Local runtimes and the CLIs are slow per listing: the wizard suggests "alert first,
    # AI after" for them and never gate mode.
    slow: bool = False

    def config(self, *, api_key: str | None = None, model: str | None = None) -> AiConfig:
        """The connection this preset stands for, with the user's key and model choice."""
        return AiConfig(
            provider=self.provider,
            base_url=self.base_url,
            api_key=SecretStr(api_key) if api_key else None,
            model=model or self.default_model,
            extra_body=self.extra_body,
            structured=self.structured,
            image_mode=self.image_mode,
            timeout_s=self.timeout_s,
        )


# Example lines for the custom command provider, shown in Advanced settings. Both use the
# user's own installed and signed-in program; we never touch its credentials.
COMMAND_EXAMPLES: dict[str, str] = {
    "codex": (
        "codex exec --skip-git-repo-check --ephemeral --ignore-user-config -s read-only "
        "--output-schema {schema_file}"
    ),
    "claude": (
        'claude -p --model haiku --tools "" --no-session-persistence --strict-mcp-config '
        '--setting-sources "" --output-format json --json-schema {schema}'
    ),
}

PRESETS: tuple[Preset, ...] = (
    Preset(
        id="openrouter",
        label="OpenRouter",
        provider="openrouter",
        base_url=OPENROUTER_BASE_URL,
        needs_key=True,
        key_url="https://openrouter.ai/settings/keys",
        default_model=DEFAULT_MODEL,
        supports_vision=True,
    ),
    Preset(
        id="openai",
        label="OpenAI",
        provider="openai_compatible",
        base_url="https://api.openai.com/v1",
        needs_key=True,
        key_url="https://platform.openai.com/api-keys",
        default_model="gpt-5-nano",
        supports_vision=True,
        extra_body={"reasoning_effort": "minimal"},
    ),
    Preset(
        id="gemini",
        label="Google Gemini",
        provider="openai_compatible",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        needs_key=True,
        key_url="https://aistudio.google.com/apikey",
        default_model="gemini-3.1-flash-lite",
        supports_vision=True,
        # Thinking cannot be switched off on Gemini 3; minimal is the lowest level.
        extra_body={"reasoning_effort": "minimal"},
        image_mode="base64",
    ),
    Preset(
        id="groq",
        label="Groq",
        provider="openai_compatible",
        base_url="https://api.groq.com/openai/v1",
        needs_key=True,
        key_url="https://console.groq.com/keys",
        default_model="qwen/qwen3.8-27b",
        supports_vision=True,
        structured="json_object",
    ),
    # Any other service that speaks OpenAI's Chat Completions (llama.cpp, vLLM, a gateway):
    # the person gives the address, the model and a key if it needs one. Unknown speed, so
    # the generous timeout of a local model.
    Preset(
        id="custom",
        label="OpenAI-compatible",
        provider="openai_compatible",
        needs_key=False,
        default_model="",
        supports_vision=False,
        timeout_s=60.0,
    ),
    Preset(
        id="ollama",
        label="Ollama",
        provider="openai_compatible",
        base_url="http://localhost:11434/v1",
        needs_key=False,
        default_model="qwen3-vl:4b",
        supports_vision=True,
        image_mode="base64",
        timeout_s=60.0,
        slow=True,
    ),
    Preset(
        id="lmstudio",
        label="LM Studio",
        provider="openai_compatible",
        base_url="http://localhost:1234/v1",
        needs_key=False,
        default_model="",
        supports_vision=True,
        image_mode="base64",
        timeout_s=60.0,
        slow=True,
    ),
    Preset(
        id="codex_cli",
        label="Codex CLI",
        provider="codex_cli",
        needs_key=False,
        key_url="https://developers.openai.com/codex/cli",
        default_model="",
        supports_vision=True,
        timeout_s=120.0,
        slow=True,
    ),
    Preset(
        id="command",
        label="Custom command",
        provider="command",
        needs_key=False,
        default_model="",
        supports_vision=False,
        structured="prompt",
        timeout_s=60.0,
        slow=True,
    ),
)


def preset(preset_id: str) -> Preset:
    """The preset with this id. Raises KeyError for an unknown one."""
    for candidate in PRESETS:
        if candidate.id == preset_id:
            return candidate
    raise KeyError(preset_id)
