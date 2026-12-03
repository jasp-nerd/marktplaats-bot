"""Shared fakes for the AI tests: a scripted chat endpoint, a listing and model replies.

Named like a test module so it stays inside the AI workstream's files; it holds no tests.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx

from marktplaats_monitor.ai.config import AiConfig
from marktplaats_monitor.marktplaats.models import Listing

PHOTO = "https://images.marktplaats.com/api/v1/hz-mp/images/{n}?rule=ecg_mp_eps$_85.jpg"
WISH = "Racefiets voor iemand van 1,80 m (framemaat 55-57), max 300 euro, geen damesfiets"


def listing(**overrides: Any) -> Listing:
    fields: dict[str, Any] = {
        "item_id": "m2471830492",
        "site": "nl",
        "title": "Gazelle Squadra 105, framemaat 56",
        "url": "https://www.marktplaats.nl/v/m2471830492",
        "description": "Nette racefiets, Shimano 105, altijd binnen gestaan",
        "price_cents": 25000,
        "price_type": "FIXED",
        "city": "Utrecht",
        "seller_name": "Koen",
        "photo_urls": tuple(PHOTO.format(n=n) for n in range(5)),
        "attributes": {"condition": "Gebruikt"},
        "condition": "Gebruikt",
        "delivery": "Ophalen",
    }
    return Listing(**(fields | overrides))


def verdict_content(**overrides: Any) -> dict[str, Any]:
    """A reply in the judging schema: a fitting bike at a fair price."""
    content: dict[str, Any] = {
        "checks": [
            {"requirement": "Racefiets", "status": "met", "evidence": "titel"},
            {"requirement": "Framemaat 55-57", "status": "met", "evidence": "56"},
            {"requirement": "Max 300 euro", "status": "met", "evidence": "250"},
        ],
        "verdict": "alert",
        "summary": "Racefiets in jouw maat met 105, binnen budget.",
        "reasons": ["Maat 56 past", "Shimano 105", "Binnen budget"],
        "fair_price_eur": {"low": 250, "high": 400},
        "price_verdict": "good",
        "red_flags": [],
        "scam_risk": "low",
        "ask_seller": "Zijn er recent onderdelen vervangen?",
    }
    return content | overrides


def chat_reply(
    content: dict[str, Any] | str,
    *,
    cost: float | None = 0.0005,
    model: str = "anthropic/claude-haiku-5.5",
) -> httpx.Response:
    text = content if isinstance(content, str) else json.dumps(content)
    usage: dict[str, Any] = {"prompt_tokens": 900, "completion_tokens": 300}
    if cost is not None:
        usage["cost"] = cost
    return httpx.Response(
        200,
        json={
            "model": model,
            "choices": [{"message": {"role": "assistant", "content": text}}],
            "usage": usage,
        },
    )


class Endpoint:
    """A chat endpoint that answers from a script and keeps every request it got."""

    def __init__(self, *responses: httpx.Response | Callable[[httpx.Request], httpx.Response]):
        self._responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if not self._responses:
            raise AssertionError(f"unexpected request {request.method} {request.url}")
        response = self._responses.pop(0)
        return response(request) if callable(response) else response

    def bodies(self) -> list[dict[str, Any]]:
        """The JSON bodies of the POSTs, in order (photo downloads are GETs)."""
        return [json.loads(r.content) for r in self.requests if r.method == "POST"]

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self))


def openrouter(**overrides: Any) -> AiConfig:
    fields: dict[str, Any] = {"api_key": "sk-or-test", "timeout_s": 5.0}
    return AiConfig.model_validate(fields | overrides)
