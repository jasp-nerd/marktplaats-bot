"""The Chat Completions client: request shape, structured-output fallback, retries, errors."""

from __future__ import annotations

import base64

import httpx
import pytest

from marktplaats_monitor.ai import providers
from marktplaats_monitor.ai.providers import AiError, ChatProvider, Prompt, parse_json, vision_url
from tests.unit.test_ai_fakes import Endpoint, chat_reply, openrouter

SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}


def prompt(photos: tuple[str, ...] = ()) -> Prompt:
    return Prompt(system="sys", user="user", schema=SCHEMA, schema_name="t", photo_urls=photos)


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(providers, "RETRY_BASE_S", 0.0)


async def test_strict_schema_reply_is_parsed_with_its_cost() -> None:
    endpoint = Endpoint(chat_reply({"ok": True}, cost=0.0007))
    async with endpoint.client() as http:
        answer = await ChatProvider(openrouter(), http).complete(prompt())
    assert (answer.content, answer.cost_usd) == ({"ok": True}, 0.0007)


async def test_request_asks_for_the_strict_schema() -> None:
    endpoint = Endpoint(chat_reply({"ok": True}))
    async with endpoint.client() as http:
        await ChatProvider(openrouter(), http).complete(prompt())
    assert endpoint.bodies()[0]["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "t", "strict": True, "schema": SCHEMA},
    }


async def test_openrouter_request_denies_data_collection_and_thinking() -> None:
    endpoint = Endpoint(chat_reply({"ok": True}))
    async with endpoint.client() as http:
        await ChatProvider(openrouter(), http).complete(prompt())
    body = endpoint.bodies()[0]
    assert (body["provider"], body["reasoning"]) == (
        {"require_parameters": True, "data_collection": "deny"},
        {"enabled": False},
    )


async def test_openrouter_request_carries_key_and_app_title() -> None:
    endpoint = Endpoint(chat_reply({"ok": True}))
    async with endpoint.client() as http:
        await ChatProvider(openrouter(), http).complete(prompt())
    headers = endpoint.requests[0].headers
    assert (headers["authorization"], headers["x-openrouter-title"]) == (
        "Bearer sk-or-test",
        "Marktplaats monitor",
    )


async def test_other_endpoints_get_no_openrouter_fields() -> None:
    endpoint = Endpoint(chat_reply({"ok": True}))
    cfg = openrouter(provider="openai_compatible", base_url="https://api.openai.com/v1")
    async with endpoint.client() as http:
        await ChatProvider(cfg, http).complete(prompt())
    assert {"provider", "reasoning"}.isdisjoint(endpoint.bodies()[0])


async def test_extra_body_is_sent() -> None:
    endpoint = Endpoint(chat_reply({"ok": True}))
    cfg = openrouter(provider="openai_compatible", extra_body={"reasoning_effort": "minimal"})
    async with endpoint.client() as http:
        await ChatProvider(cfg, http).complete(prompt())
    assert endpoint.bodies()[0]["reasoning_effort"] == "minimal"


async def test_refused_schema_steps_down_to_json_object() -> None:
    refusal = httpx.Response(
        400, json={"error": {"message": "response_format json_schema unsupported"}}
    )
    endpoint = Endpoint(refusal, chat_reply({"ok": True}))
    async with endpoint.client() as http:
        provider = ChatProvider(openrouter(provider="openai_compatible"), http)
        answer = await provider.complete(prompt())
    assert (answer.content, endpoint.bodies()[1]["response_format"]) == (
        {"ok": True},
        {"type": "json_object"},
    )


async def test_step_down_puts_the_schema_in_the_prompt_and_is_remembered() -> None:
    refusal = httpx.Response(400, text="json_schema is not supported")
    endpoint = Endpoint(refusal, chat_reply({"ok": True}), chat_reply({"ok": True}))
    async with endpoint.client() as http:
        provider = ChatProvider(openrouter(provider="openai_compatible"), http)
        await provider.complete(prompt())
        await provider.complete(prompt())
    third = endpoint.bodies()[2]
    assert (third["response_format"]["type"], '"ok"' in third["messages"][0]["content"]) == (
        "json_object",
        True,
    )


async def test_prompt_mode_reads_json_wrapped_in_chatter() -> None:
    reply = 'Here you go:\n```json\n{"ok": true}\n```\nAnything else?'
    endpoint = Endpoint(chat_reply(reply))
    async with endpoint.client() as http:
        answer = await ChatProvider(openrouter(structured="prompt"), http).complete(prompt())
    assert answer.content == {"ok": True}


async def test_prompt_mode_sends_no_response_format() -> None:
    endpoint = Endpoint(chat_reply({"ok": True}))
    async with endpoint.client() as http:
        await ChatProvider(openrouter(structured="prompt"), http).complete(prompt())
    assert "response_format" not in endpoint.bodies()[0]


async def test_unreadable_reply_is_bad_output() -> None:
    endpoint = Endpoint(chat_reply("I cannot help with that."))
    async with endpoint.client() as http:
        with pytest.raises(AiError) as caught:
            await ChatProvider(openrouter(), http).complete(prompt())
    assert caught.value.code == "bad_output"


async def test_photos_go_as_image_url_parts() -> None:
    endpoint = Endpoint(chat_reply({"ok": True}))
    photos = tuple(f"https://img.example/{n}.jpg" for n in range(5))
    async with endpoint.client() as http:
        await ChatProvider(openrouter(), http).complete(prompt(photos))
    content = endpoint.bodies()[0]["messages"][1]["content"]
    assert [part["type"] for part in content] == ["text", "image_url", "image_url", "image_url"]


async def test_base64_mode_inlines_downloaded_photos() -> None:
    photo = httpx.Response(200, content=b"\xff\xd8jpeg", headers={"content-type": "image/jpeg"})
    endpoint = Endpoint(photo, chat_reply({"ok": True}))
    cfg = openrouter(provider="openai_compatible", image_mode="base64")
    async with endpoint.client() as http:
        await ChatProvider(cfg, http).complete(prompt(("https://img.example/1.jpg",)))
    part = endpoint.bodies()[0]["messages"][1]["content"][1]
    expected = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8jpeg").decode()
    assert part["image_url"]["url"] == expected


def test_vision_url_asks_for_the_358_px_size() -> None:
    url = "https://images.marktplaats.com/api/v1/x/images/abc?rule=ecg_mp_eps$_85.jpg"
    assert vision_url(url).endswith("rule=ecg_mp_eps$_83.jpg")


async def test_429_is_retried() -> None:
    endpoint = Endpoint(httpx.Response(429, headers={"retry-after": "0"}), chat_reply({"ok": True}))
    async with endpoint.client() as http:
        answer = await ChatProvider(openrouter(), http).complete(prompt())
    assert (answer.content, len(endpoint.requests)) == ({"ok": True}, 2)


async def test_dropped_connection_is_retried() -> None:
    def drop(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("reset", request=request)

    endpoint = Endpoint(drop, chat_reply({"ok": True}))
    async with endpoint.client() as http:
        answer = await ChatProvider(openrouter(), http).complete(prompt())
    assert answer.content == {"ok": True}


async def test_server_errors_give_up_after_the_retries() -> None:
    endpoint = Endpoint(*(httpx.Response(503) for _ in range(providers.RETRIES + 1)))
    async with endpoint.client() as http:
        with pytest.raises(AiError) as caught:
            await ChatProvider(openrouter(), http).complete(prompt())
    assert (caught.value.code, len(endpoint.requests)) == ("unreachable", providers.RETRIES + 1)


async def test_rate_limit_that_persists_is_reported() -> None:
    endpoint = Endpoint(*(httpx.Response(429) for _ in range(providers.RETRIES + 1)))
    async with endpoint.client() as http:
        with pytest.raises(AiError) as caught:
            await ChatProvider(openrouter(), http).complete(prompt())
    assert caught.value.code == "rate_limited"


@pytest.mark.parametrize(
    ("status", "code"),
    [(401, "auth"), (403, "auth"), (402, "no_credit"), (404, "model"), (400, "rejected")],
)
async def test_refusals_are_not_retried(status: int, code: str) -> None:
    endpoint = Endpoint(httpx.Response(status, json={"error": {"message": "nope"}}))
    async with endpoint.client() as http:
        with pytest.raises(AiError) as caught:
            await ChatProvider(openrouter(), http).complete(prompt())
    assert (caught.value.code, len(endpoint.requests)) == (code, 1)


async def test_timeout_is_reported_as_timeout() -> None:
    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    endpoint = Endpoint(slow)
    async with endpoint.client() as http:
        with pytest.raises(AiError) as caught:
            await ChatProvider(openrouter(), http).complete(prompt())
    assert caught.value.code == "timeout"


async def test_list_models_reads_the_model_ids() -> None:
    models = httpx.Response(200, json={"data": [{"id": "b/model"}, {"id": "a/model"}]})
    endpoint = Endpoint(models)
    async with endpoint.client() as http:
        found = await ChatProvider(openrouter(), http).list_models()
    assert (found, endpoint.requests[0].url.path) == (["a/model", "b/model"], "/api/v1/models")


def test_parse_json_rejects_a_list() -> None:
    with pytest.raises(AiError):
        parse_json("[1, 2]")
