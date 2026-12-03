"""OpenRouter's OAuth PKCE flow: challenge, authorisation URL and code exchange."""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from pydantic import SecretStr

from marktplaats_monitor.ai import openrouter_oauth as oauth
from tests.unit.test_ai_fakes import Endpoint


def test_challenge_matches_the_rfc_7636_example() -> None:
    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    assert oauth.code_challenge(verifier) == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def test_verifier_is_long_enough_and_url_safe() -> None:
    verifier = oauth.new_verifier()
    assert (
        len(verifier),
        set(verifier) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"),
    ) == (64, True)


def test_start_builds_the_authorisation_url() -> None:
    pending = oauth.start("http://localhost:8090/ai/openrouter/callback", limit_usd=5)
    url = urlsplit(pending.url)
    query = {key: values[0] for key, values in parse_qs(url.query).items()}
    assert (f"{url.scheme}://{url.netloc}{url.path}", query) == (
        "https://openrouter.ai/auth",
        {
            "callback_url": "http://localhost:8090/ai/openrouter/callback",
            "code_challenge": oauth.code_challenge(pending.verifier.get_secret_value()),
            "code_challenge_method": "S256",
            "state": pending.state,
            "limit": "5.00",
            "key_label": "Marktplaats monitor",
        },
    )


def test_headless_flow_has_no_callback_or_state() -> None:
    query = parse_qs(urlsplit(oauth.start(None).url).query)
    assert {"callback_url", "state"}.isdisjoint(query)


async def test_exchange_sends_code_and_verifier_and_returns_the_key() -> None:
    endpoint = Endpoint(httpx.Response(200, json={"key": "sk-or-v1-new"}))
    async with endpoint.client() as http:
        key = await oauth.exchange_code(http, code="abc", verifier=SecretStr("v" * 64))
    sent = json.loads(endpoint.requests[0].content)
    assert (key.get_secret_value(), str(endpoint.requests[0].url), sent) == (
        "sk-or-v1-new",
        "https://openrouter.ai/api/v1/auth/keys",
        {"code": "abc", "code_verifier": "v" * 64, "code_challenge_method": "S256"},
    )


async def test_expired_code_is_an_oauth_error() -> None:
    refusal = httpx.Response(403, json={"error": {"message": "Authorization code expired"}})
    endpoint = Endpoint(refusal)
    async with endpoint.client() as http:
        with pytest.raises(oauth.OAuthError) as caught:
            await oauth.exchange_code(http, code="old", verifier=SecretStr("v" * 64))
    assert caught.value.status == 403


async def test_answer_without_a_key_is_an_oauth_error() -> None:
    endpoint = Endpoint(httpx.Response(200, json={"user_id": "x"}))
    async with endpoint.client() as http:
        with pytest.raises(oauth.OAuthError):
            await oauth.exchange_code(http, code="abc", verifier=SecretStr("v" * 64))
