"""Shared pieces for the sender and bot tests: listings, alerts, a recording HTTP endpoint,
and independent checks of the platforms' documented limits.

The limit checks are written separately from the code under test on purpose: reusing the
sender's own component counter would only prove the code agrees with itself.
"""

from __future__ import annotations

import html
import json
import re
from collections.abc import Callable
from typing import Any

import httpx

from marktplaats_monitor.deliver.ratelimit import RateLimits
from marktplaats_monitor.deliver.render import Alert
from marktplaats_monitor.marktplaats.models import Listing

# 2026-12-03 14:02:09 UTC: a fixed moment, so times and ages in alerts never drift.
NOW = 1_796_306_529
TOKEN = "123456:test-token"


def listing(item_id: str = "m2472737334", **fields: Any) -> Listing:
    values: dict[str, Any] = {
        "item_id": item_id,
        "site": "nl",
        "title": "Gazelle racefiets 58 cm",
        "url": f"https://www.marktplaats.nl/v/fietsen/racefietsen/{item_id}-gazelle",
        "price_cents": 27500,
        "price_type": "FIXED",
        "city": "Utrecht",
        "distance_m": 4200,
        "seller_id": 27087285,
        "seller_name": "Sanne",
        "photo_urls": (
            f"https://images.marktplaats.com/{item_id}-1.jpg",
            f"https://images.marktplaats.com/{item_id}-2.jpg",
        ),
        "condition": "Zo goed als nieuw",
        "delivery": "Ophalen",
    }
    values.update(fields)
    return Listing(**values)


def alert(outbox_id: int = 1, *, item: Listing | None = None, **fields: Any) -> Alert:
    values: dict[str, Any] = {
        "outbox_id": outbox_id,
        "listing": item or listing(f"m24727373{outbox_id:02d}"),
        "search_id": 3,
        "search_name": "Racefiets",
        "search_link": "https://www.marktplaats.nl/q/racefiets/",
        "detected_at": NOW,
    }
    values.update(fields)
    return Alert(**values)


class Recorder:
    """Captures requests and replays scripted responses; then answers `default`."""

    def __init__(
        self,
        *responses: httpx.Response,
        default: Callable[[httpx.Request], httpx.Response] | None = None,
    ) -> None:
        self.requests: list[httpx.Request] = []
        self._responses = list(responses)
        self._default = default

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self._responses:
            return self._responses.pop(0)
        if self._default is not None:
            return self._default(request)
        return httpx.Response(
            200, json={"ok": True, "result": {"message_id": len(self.requests), "chat": {"id": 42}}}
        )

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))

    def payload(self, index: int = 0) -> Any:
        return json.loads(self.requests[index].content)

    def method(self, index: int = 0) -> str:
        return self.requests[index].url.path.rsplit("/", 1)[-1]

    def methods(self) -> list[str]:
        return [self.method(i) for i in range(len(self.requests))]


def telegram_error(status: int, description: str, **parameters: Any) -> httpx.Response:
    body: dict[str, Any] = {"ok": False, "error_code": status, "description": description}
    if parameters:
        body["parameters"] = parameters
    return httpx.Response(status, json=body)


def instant_limits() -> RateLimits:
    """A registry whose buckets never actually wait, so tests do not either."""

    async def no_sleep(_: float) -> None:
        return None

    return RateLimits(sleep=no_sleep)


# --- Discord's documented limits ------------------------------------------------------

_CONTAINER_CHILDREN = {1, 9, 10, 12, 13, 14}
_TOP_LEVEL = {*_CONTAINER_CHILDREN, 17}


def _flatten(
    components: list[dict[str, Any]], parent: int | None
) -> list[tuple[dict[str, Any], int | None]]:
    found: list[tuple[dict[str, Any], int | None]] = []
    for component in components:
        found.append((component, parent))
        if "accessory" in component:
            found.append((component["accessory"], component["type"]))
        found.extend(_flatten(component.get("components", []), component["type"]))
    return found


def cv2_problems(payload: dict[str, Any]) -> list[str]:
    """Everything about a Components V2 webhook payload that Discord would refuse."""
    problems: list[str] = []
    if not payload.get("flags", 0) & (1 << 15):
        problems.append("IS_COMPONENTS_V2 flag missing")
    problems += [
        f"{key} not allowed with Components V2" for key in ("content", "embeds") if key in payload
    ]
    every = _flatten(payload["components"], None)
    for component, parent in every:
        kind = component["type"]
        if parent is None and kind not in _TOP_LEVEL:
            problems.append(f"type {kind} cannot be top level")
        if parent == 17 and kind not in _CONTAINER_CHILDREN:
            problems.append(f"type {kind} cannot sit in a container")
        if kind == 2 and (component.get("style") != 5 or "custom_id" in component):
            problems.append("only link buttons work on a plain webhook")
        if kind == 1 and not 1 <= len(component["components"]) <= 5:
            problems.append("action row needs 1 to 5 buttons")
        if kind == 12 and not 1 <= len(component["items"]) <= 10:
            problems.append("gallery needs 1 to 10 items")
    if len(every) > 40:
        problems.append(f"{len(every)} components, over 40")
    text = sum(len(c["content"]) for c, _ in every if c["type"] == 10)
    if text > 4000:
        problems.append(f"{text} text characters, over 4000")
    return problems


def discord_text(payload: dict[str, Any]) -> str:
    """Every text display in a Components V2 payload, joined."""
    return "\n".join(
        c["content"] for c, _ in _flatten(payload["components"], None) if c["type"] == 10
    )


def discord_buttons(payload: dict[str, Any]) -> list[dict[str, Any]]:
    return [c for c, _ in _flatten(payload["components"], None) if c["type"] == 2]


# --- Telegram -------------------------------------------------------------------------


def telegram_length(markup: str) -> int:
    """Characters after entity parsing, in UTF-16 units, as Telegram counts them."""
    text = html.unescape(re.sub(r"<[^>]*>", "", markup))
    return len(text.encode("utf-16-le")) // 2
