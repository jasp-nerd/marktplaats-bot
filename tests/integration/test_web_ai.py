"""Connecting an AI from the dashboard: the provider card, its test button, disconnecting,
and OpenRouter in one click (OAuth with PKCE, the key traded on the server).

The AI services and OpenRouter are the `outgoing` mock; keys are made up and checked never
to come back into a page.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from marktplaats_monitor.ai.hub import AiHub
from marktplaats_monitor.db import Repo
from marktplaats_monitor.web import ai_forms
from tests.integration.web_kit import BASE, Outgoing

KEY = "sk-test-0123456789abcdef"  # gitleaks:allow (made up)
FRESH_KEY = "sk-or-v1-fresh-key-1234"  # gitleaks:allow (made up)
JSON = {"Accept": "application/json"}


@pytest.fixture(autouse=True)
async def _english(repo: Repo) -> None:
    await repo.settings.update(language="en")


@pytest.fixture(autouse=True)
def _nothing_detected(monkeypatch: pytest.MonkeyPatch) -> None:
    async def none(context: Any) -> dict[str, Any]:
        del context
        return {"codex": False, "ollama": None, "lmstudio": None}

    monkeypatch.setattr(ai_forms, "detected", none)


def _hub(web: TestClient) -> AiHub:
    hub: AiHub = web.app.state.ctx.ai  # type: ignore[attr-defined]
    return hub


def _save(web: TestClient, **fields: str) -> Any:
    form = {"preset": "key", "key_preset": "openai", "api_key": KEY, **fields}
    return web.post("/settings/ai", data=form, follow_redirects=False)


def _chat_answer(outgoing: Outgoing) -> None:
    """An OpenAI-compatible service that answers the connection check."""
    outgoing.answer(
        "/chat/completions",
        200,
        {
            "model": "gpt-test",
            "choices": [{"message": {"role": "assistant", "content": json.dumps({"ok": True})}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 3},
        },
    )


# --- Saving the card --------------------------------------------------------------------


async def test_a_pasted_key_is_saved(web: TestClient) -> None:
    _save(web)

    cfg = await _hub(web).config()
    assert cfg is not None and cfg.api_key is not None
    assert (_hub(web).preset, cfg.api_key.get_secret_value()) == ("openai", KEY)


def test_saving_goes_back_to_settings(web: TestClient) -> None:
    assert _save(web).headers["location"] == "/settings#ai"


def test_saving_goes_back_where_it_was_asked_from(web: TestClient) -> None:
    assert _save(web, next="/welcome/ai").headers["location"] == "/welcome/ai"


def test_saving_never_goes_to_another_site(web: TestClient) -> None:
    assert _save(web, next="//evil.example").headers["location"] == "/settings#ai"


def test_a_key_choice_without_a_key_says_so_under_the_field(web: TestClient) -> None:
    answer = web.post("/settings/ai", data={"preset": "key", "key_preset": "openai"}, headers=JSON)

    assert answer.json()["errors"] == {"api_key": "Paste your API key."}


async def test_an_empty_key_field_keeps_the_saved_key(web: TestClient) -> None:
    _save(web)

    _save(web, api_key="", model="gpt-other")

    cfg = await _hub(web).config()
    assert cfg is not None and cfg.api_key is not None
    assert (cfg.api_key.get_secret_value(), cfg.model) == (KEY, "gpt-other")


async def test_a_local_model_needs_a_model(web: TestClient) -> None:
    answer = web.post("/settings/ai", data={"preset": "ollama"}, headers=JSON)

    assert list(answer.json()["errors"]) == ["local_model"]


async def test_a_local_model_is_saved_with_the_address_it_was_found_on(
    web: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def from_a_container(context: Any) -> dict[str, Any]:
        del context
        return {
            "codex": False,
            "ollama": ["qwen3-vl:4b"],
            "lmstudio": None,
            "ollama_url": "http://host.docker.internal:11434/v1",
            "lmstudio_url": None,
        }

    monkeypatch.setattr(ai_forms, "detected", from_a_container)

    web.post("/settings/ai", data={"preset": "ollama", "local_model": "qwen3-vl:4b"})

    cfg = await _hub(web).config()
    assert cfg is not None and cfg.base_url == "http://host.docker.internal:11434/v1"


async def test_a_custom_command_is_saved(web: TestClient) -> None:
    web.post("/settings/ai", data={"preset": "command", "command": "my-ai --json"})

    cfg = await _hub(web).config()
    assert cfg is not None and cfg.command == "my-ai --json"


def _from_the_network(web: TestClient) -> TestClient:
    """The same dashboard, opened from another device on the home network."""
    return TestClient(web.app, base_url=BASE, client=("192.168.1.30", 50000))


async def test_a_custom_command_from_another_device_is_refused(web: TestClient) -> None:
    answer = _from_the_network(web).post(
        "/settings/ai", data={"preset": "command", "command": "rm -rf ~"}, headers=JSON
    )

    assert (answer.status_code, await _hub(web).config()) == (400, None)
    assert "password" in answer.json()["message"]


async def test_a_custom_command_is_not_even_tried_from_another_device(web: TestClient) -> None:
    answer = _from_the_network(web).post(
        "/api/ai/test", data={"preset": "command", "command": "touch /tmp/x"}, headers=JSON
    )

    assert answer.json()["ok"] is False
    assert "password" in answer.json()["message"]


async def test_with_a_password_another_device_may_set_a_command(
    make_web: Callable[..., TestClient],
) -> None:
    signed_in = make_web(web_auth_token=SecretStr("a-long-password"))
    phone = _from_the_network(signed_in)
    phone.cookies = signed_in.cookies

    phone.post("/settings/ai", data={"preset": "command", "command": "my-ai --json"})

    cfg = await _hub(signed_in).config()
    assert cfg is not None and cfg.command == "my-ai --json"


async def test_switching_provider_keeps_the_daily_limit(web: TestClient) -> None:
    _save(web)
    cfg = await _hub(web).config()
    assert cfg is not None
    await _hub(web).save(cfg.model_copy(update={"daily_budget_usd": 0.5}), preset="openai")

    web.post("/settings/ai", data={"preset": "command", "command": "my-ai"})

    after = await _hub(web).config()
    assert after is not None and after.daily_budget_usd == 0.5


async def test_disconnecting_forgets_the_key(web: TestClient) -> None:
    _save(web)

    web.post("/settings/ai/disconnect")

    assert await _hub(web).config() is None


async def test_the_card_shows_a_saved_key_only_as_a_hint(web: TestClient) -> None:
    _save(web)

    page = await ai_forms.providers(web.app.state.ctx, next_url="/settings#ai")  # type: ignore[attr-defined]

    assert (page["ai"]["key_hint"], page["ai"]["preset"]) == ("sk-test-...cdef", "key")


def test_the_wizard_page_never_shows_the_key(web: TestClient) -> None:
    _save(web)

    assert KEY not in web.get("/welcome/ai").text


# --- Testing ----------------------------------------------------------------------------


def test_a_working_key_says_which_model_answered(web: TestClient, outgoing: Outgoing) -> None:
    _chat_answer(outgoing)

    answer = web.post(
        "/api/ai/test",
        data={"preset": "key", "key_preset": "openai", "api_key": KEY},
        headers=JSON,
    )

    assert (answer.json()["ok"], "gpt-test" in answer.json()["message"]) == (True, True)


def test_a_refused_key_says_to_copy_it_again(web: TestClient, outgoing: Outgoing) -> None:
    outgoing.answer("/chat/completions", 401, {"error": {"message": "invalid api key"}})

    answer = web.post(
        "/api/ai/test",
        data={"preset": "key", "key_preset": "openai", "api_key": KEY},
        headers=JSON,
    )

    assert "doesn't accept this key" in answer.json()["message"]


async def test_testing_does_not_save(web: TestClient, outgoing: Outgoing) -> None:
    _chat_answer(outgoing)

    web.post(
        "/api/ai/test",
        data={"preset": "key", "key_preset": "openai", "api_key": KEY},
        headers=JSON,
    )

    assert await _hub(web).config() is None


# --- Another OpenAI-compatible service --------------------------------------------------

LLAMA = "http://llm.home.arpa:8080/v1"


def _custom(**fields: str) -> dict[str, str]:
    return {"preset": "key", "key_preset": "custom", "base_url": LLAMA, "model": "qwen3", **fields}


async def test_another_service_is_saved_with_its_address_and_no_key(web: TestClient) -> None:
    web.post("/settings/ai", data=_custom(base_url=LLAMA + "/"))

    cfg = await _hub(web).config()
    assert cfg is not None
    assert (cfg.base_url, cfg.model, cfg.api_key, _hub(web).preset) == (
        LLAMA,
        "qwen3",
        None,
        "custom",
    )


@pytest.mark.parametrize("address", ["", "llm.home.arpa:8080", "file:///etc/passwd", "ftp://x/v1"])
def test_another_service_needs_a_web_address(web: TestClient, address: str) -> None:
    answer = web.post("/settings/ai", data=_custom(base_url=address), headers=JSON)

    assert answer.json()["errors"] == {
        "base_url": "Enter an address that starts with http:// or https://."
    }


def test_another_service_needs_a_model(web: TestClient) -> None:
    answer = web.post("/settings/ai", data=_custom(model=""), headers=JSON)

    assert answer.json()["errors"] == {"model": "Enter the name of the model."}


def test_another_service_can_be_tested_before_saving(web: TestClient, outgoing: Outgoing) -> None:
    _chat_answer(outgoing)

    answer = web.post("/api/ai/test", data=_custom(api_key=KEY), headers=JSON)

    assert answer.json()["ok"] is True
    assert str(outgoing.requests[-1].url) == f"{LLAMA}/chat/completions"


async def test_a_saved_key_never_goes_to_a_new_address(web: TestClient) -> None:
    web.post("/settings/ai", data=_custom(api_key=KEY))

    web.post("/settings/ai", data=_custom(base_url="https://elsewhere.example/v1"))

    cfg = await _hub(web).config()
    assert cfg is not None and cfg.api_key is None


async def test_a_saved_key_stays_for_the_same_address(web: TestClient) -> None:
    web.post("/settings/ai", data=_custom(api_key=KEY))

    web.post("/settings/ai", data=_custom(model="qwen3-big"))

    cfg = await _hub(web).config()
    assert cfg is not None and cfg.api_key is not None
    assert (cfg.api_key.get_secret_value(), cfg.model) == (KEY, "qwen3-big")


async def test_the_settings_page_shows_the_saved_address(web: TestClient) -> None:
    web.post("/settings/ai", data=_custom())

    assert LLAMA in web.get("/settings").text


def test_the_model_is_optional_except_for_another_service(web: TestClient) -> None:
    optional = "<small data-ai-optional hidden>"
    before = optional in web.get("/settings").text

    web.post("/settings/ai", data=_custom())

    assert (before, optional in web.get("/settings").text) == (False, True)


def test_testing_with_nothing_connected_asks_to_pick(web: TestClient) -> None:
    answer = web.post("/api/ai/test", data={}, headers=JSON)

    assert (answer.status_code, answer.json()["message"]) == (400, "Pick an AI service first.")


# --- OpenRouter in one click -------------------------------------------------------------


def _start(web: TestClient, next_url: str = "/welcome/ai") -> dict[str, list[str]]:
    answer = web.get(f"/ai/openrouter/start?next={next_url}", follow_redirects=False)
    target = urlsplit(answer.headers["location"])
    assert target.netloc == "openrouter.ai"
    return parse_qs(target.query)


def test_connecting_sends_the_browser_to_openrouter_and_back_here(web: TestClient) -> None:
    query = _start(web)

    assert query["callback_url"] == ["http://127.0.0.1/ai/openrouter/callback"]
    assert query["code_challenge_method"] == ["S256"]


async def test_the_code_coming_back_is_traded_for_a_key(
    web: TestClient, outgoing: Outgoing
) -> None:
    outgoing.answer("/auth/keys", 200, {"key": FRESH_KEY})
    state = _start(web)["state"][0]

    answer = web.get(f"/ai/openrouter/callback?code=abc&state={state}", follow_redirects=False)

    cfg = await _hub(web).config()
    assert cfg is not None and cfg.api_key is not None
    assert (answer.headers["location"], _hub(web).preset) == ("/welcome/ai", "openrouter")
    assert cfg.api_key.get_secret_value() == FRESH_KEY


def test_the_verifier_is_sent_to_openrouter_not_the_browser(
    web: TestClient, outgoing: Outgoing
) -> None:
    outgoing.answer("/auth/keys", 200, {"key": FRESH_KEY})
    state = _start(web)["state"][0]

    web.get(f"/ai/openrouter/callback?code=abc&state={state}", follow_redirects=False)

    [trade] = [r for r in outgoing.requests if "/auth/keys" in str(r.url)]
    assert json.loads(trade.content)["code_verifier"]


async def test_an_unknown_state_saves_nothing(web: TestClient) -> None:
    answer = web.get("/ai/openrouter/callback?code=abc&state=made-up", follow_redirects=False)

    assert (answer.headers["location"], await _hub(web).config()) == ("/settings#ai", None)


async def test_a_refused_code_saves_nothing(web: TestClient, outgoing: Outgoing) -> None:
    outgoing.answer("/auth/keys", 403, {"error": "invalid code"})
    state = _start(web)["state"][0]

    web.get(f"/ai/openrouter/callback?code=abc&state={state}", follow_redirects=False)

    assert await _hub(web).config() is None


async def test_a_code_works_only_once(web: TestClient, outgoing: Outgoing) -> None:
    outgoing.answer("/auth/keys", 200, {"key": FRESH_KEY})
    state = _start(web)["state"][0]
    web.get(f"/ai/openrouter/callback?code=abc&state={state}", follow_redirects=False)
    web.post("/settings/ai/disconnect")

    web.get(f"/ai/openrouter/callback?code=abc&state={state}", follow_redirects=False)

    assert await _hub(web).config() is None
