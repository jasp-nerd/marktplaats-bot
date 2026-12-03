"""A signed JSON POST to a URL of your choosing.

The cheapest channel to support and the one that covers everything we did not build: n8n,
Home Assistant, a shell script behind a tiny server. The payload is a contract: changing a
field breaks other people's automations, so fields are only ever added, and anything else
bumps `version`.

Contract, version 1. One POST per search (or per watch), so `search` is always right:

    {
      "version": 1,
      "event": "listing" | "price_drop" | "reserved" | "unreserved" | "gone"
               | "seller_upload" | "ai_update" | "status",
      "sent_at": "2026-12-03T14:02:09+00:00",
      "search": {"id": 12, "name": "Racefiets", "url": "https://www.marktplaats.nl/q/..."}
                | null,                        # null for a watch's events
      "watch_id": 7 | null,
      "listings": [
        {
          "id": "m2472737334",                 # a: business (Admarkt), m: everyone else
          "dedup_key": "nl:m2472737334",       # the same ad on 2dehands and 2ememain
          "site": "nl" | "be-nl" | "be-fr",
          "title": "...", "description": "..." | null,
          "url": "https://www.marktplaats.nl/m2472737334",
          "app_url": "https://link.marktplaats.nl/m2472737334",
          "price_cents": 27500 | null,         # integer cents, never a float
          "price_type": "FIXED" | "MIN_BID" | "FAST_BID" | "FREE" | "SEE_DESCRIPTION"
                        | "NOTK" | "ON_REQUEST" | "EXCHANGE" | "RESERVED" | "UNKNOWN",
          "price_text": "€ 275",               # as the alert shows it, in its language
          "previous_price_cents": 30000 | null,# price drops only
          "typical_price_cents": 40000 | null, # the search's median
          "deal_pct": 31 | null,               # % under the typical price
          "city": "Utrecht" | null, "distance_m": 4200 | null,
          "condition": "Zo goed als nieuw" | null, "delivery": "Ophalen" | null,
          "seller": {"id": 123, "name": "Thomas", "business": false, "verified": true}
                    | null,
          "promoted": false, "wanted": false,
          "photos": ["https://..."],
          "posted_at": "...ISO 8601..." | null, "detected_at": "...ISO 8601..." | null,
          "silent": false,
          "ai": {"decision": "alert" | "maybe" | "skip", "summary": "...",
                 "fair_price_low_cents": 22000 | null, "fair_price_high_cents": 32000 | null,
                 "price_label": "bargain" | "good" | "fair" | "high" | "unknown",
                 "red_flags": ["..."], "ask_seller": "..." | null, "model": "...",
                 "reasons": ["..."],          # why, in up to three short lines
                 "requirements": [            # the wish's hard requirements, checked
                   {"text": "Framemaat 55 tot 57", "status": "met" | "unmet" | "unknown"}
                 ]} | null
        }
      ]
    }

A status notice is `{"version": 1, "event": "status", "sent_at": ..., "message": "..."}`.

With a `secret`, every request is signed so the receiver can tell it came from here:
`X-Marktplaats-Monitor-Signature: sha256=<hex>` is the HMAC-SHA256 of
`<X-Marktplaats-Monitor-Timestamp>.<raw body>` under the secret. The timestamp lets a
receiver refuse replays of an old request.

Answers: 2xx is delivered; 429 waits (honouring Retry-After) without costing a try; 401,
403, 404 and 410 switch the destination off (the address or secret is wrong, and asking
again will not change that); any other 4xx refuses that one request; 5xx and network
trouble are retried.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from datetime import UTC, datetime
from typing import Any, Final

import httpx

from marktplaats_monitor.deliver.base import SendResult, require
from marktplaats_monitor.deliver.ratelimit import RateLimits
from marktplaats_monitor.deliver.render import Alert, view
from marktplaats_monitor.deliver.sendloop import Message, Outcome, send_all

PAYLOAD_VERSION: Final = 1
SIGNATURE_HEADER: Final = "X-Marktplaats-Monitor-Signature"
TIMESTAMP_HEADER: Final = "X-Marktplaats-Monitor-Timestamp"
TIMEOUT_S: Final = 20.0
MAX_BATCH: Final = 20
DEFAULT_RETRY_AFTER_S: Final = 30.0


def _iso(moment: int | datetime | None) -> str | None:
    if moment is None:
        return None
    if isinstance(moment, int):
        moment = datetime.fromtimestamp(moment, tz=UTC)
    return moment.isoformat()


def listing_json(alert: Alert) -> dict[str, Any]:
    """One alert's listing in the documented shape."""
    listing, rendered = alert.listing, view(alert)
    seller = None
    if listing.seller_id is not None or listing.seller_name:
        seller = {
            "id": listing.seller_id,
            "name": listing.seller_name,
            "business": listing.seller_business,
            "verified": listing.seller_verified,
        }
    verdict = alert.verdict
    return {
        "id": listing.item_id,
        "dedup_key": listing.dedup_key,
        "site": listing.site,
        "title": listing.title,
        "description": listing.description,
        "url": rendered.url,
        "app_url": rendered.app_url,
        "price_cents": listing.price_cents,
        "price_type": listing.price_type,
        "price_text": rendered.price,
        "previous_price_cents": alert.previous_price_cents,
        "typical_price_cents": alert.typical_price_cents,
        "deal_pct": rendered.deal_pct,
        "city": listing.city,
        "distance_m": listing.distance_m,
        "condition": listing.condition,
        "delivery": listing.delivery,
        "seller": seller,
        "promoted": listing.promoted,
        "wanted": listing.is_wanted,
        "photos": list(rendered.photos),
        "posted_at": _iso(alert.posted_at or (alert.detail.posted_at if alert.detail else None)),
        "detected_at": _iso(alert.detected_at),
        "silent": alert.silent,
        "ai": (
            {
                "decision": verdict.decision,
                "summary": verdict.summary,
                "fair_price_low_cents": verdict.fair_price_low_cents,
                "fair_price_high_cents": verdict.fair_price_high_cents,
                "price_label": verdict.price_label,
                "red_flags": list(verdict.red_flags),
                "ask_seller": verdict.ask_seller,
                "model": verdict.model,
                "reasons": list(verdict.reasons),
                "requirements": [
                    {"text": check.text, "status": check.status} for check in verdict.requirements
                ],
            }
            if verdict
            else None
        ),
    }


def payload(alerts: list[Alert], *, now: float | None = None) -> dict[str, Any]:
    """The body for alerts that share one search (or watch) and one event."""
    first = alerts[0]
    search = None
    if first.search_id is not None:
        search = {"id": first.search_id, "name": first.search_name, "url": first.search_link}
    return {
        "version": PAYLOAD_VERSION,
        "event": first.kind,
        "sent_at": _iso(int(now if now is not None else time.time())),
        "search": search,
        "watch_id": first.watch_id,
        "listings": [listing_json(alert) for alert in alerts],
    }


def sign(body: bytes, secret: str, timestamp: int) -> str:
    digest = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def _groups(alerts: list[Alert]) -> list[list[Alert]]:
    """One POST per search or watch and event kind, in the order they first appear."""
    groups: dict[tuple[int | None, int | None, str], list[Alert]] = {}
    for alert in alerts:
        groups.setdefault((alert.search_id, alert.watch_id, alert.kind), []).append(alert)
    return list(groups.values())


class WebhookSender:
    """Posts alerts as signed JSON to an endpoint of the user's choosing."""

    kind = "webhook"

    def __init__(
        self, config: dict[str, Any], *, client: httpx.AsyncClient, limits: RateLimits | None = None
    ) -> None:
        self._url = require(config, "url", self.kind)
        self._headers = {str(k): str(v) for k, v in dict(config.get("headers") or {}).items()}
        self._secret = str(config.get("secret") or "") or None
        self._client = client
        self._limits = limits or RateLimits()

    @property
    def max_batch(self) -> int:
        return MAX_BATCH

    def messages(self, alerts: list[Alert]) -> list[Message]:
        """The POSTs `send` would make, in order: also what the dashboard previews."""
        return [
            Message(payload(group), tuple(alert.outbox_id for alert in group))
            for group in _groups(alerts)
        ]

    async def send(self, alerts: list[Alert]) -> SendResult:
        return await send_all(self.messages(alerts), self._post)

    async def send_status(self, message: str) -> SendResult:
        body = {
            "version": PAYLOAD_VERSION,
            "event": "status",
            "sent_at": _iso(int(time.time())),
            "message": message,
        }
        return await send_all([Message(body, ())], self._post)

    async def aclose(self) -> None:
        """Nothing to close: the HTTP client belongs to the caller."""

    def _headers_for(self, raw: bytes, *, timestamp: int) -> dict[str, str]:
        headers = {"Content-Type": "application/json", **self._headers}
        if self._secret:
            headers[TIMESTAMP_HEADER] = str(timestamp)
            headers[SIGNATURE_HEADER] = sign(raw, self._secret, timestamp)
        return headers

    async def _post(self, message: Message) -> Outcome:  # noqa: PLR0911 - one exit per answer
        raw = json.dumps(message.payload, ensure_ascii=False).encode()
        headers = self._headers_for(raw, timestamp=int(time.time()))
        await self._limits.bucket(f"webhook:{self._url}", 2.0, 4.0).acquire()
        try:
            response = await self._client.post(
                self._url, content=raw, headers=headers, timeout=TIMEOUT_S
            )
        except httpx.HTTPError as exc:
            return Outcome.transient(f"could not reach the webhook ({type(exc).__name__})")
        status = response.status_code
        text = f"the webhook answered {status}"
        if response.is_success:
            return Outcome.sent()
        if status == httpx.codes.TOO_MANY_REQUESTS:
            return Outcome.slow_down(text, _retry_after(response))
        if status in (httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN):
            return Outcome.gone(text, "alert.problem.webhook_unauthorized")
        if status in (httpx.codes.NOT_FOUND, httpx.codes.GONE):
            return Outcome.gone(text, "alert.problem.webhook_not_found")
        if 400 <= status < 500:  # noqa: PLR2004 - client errors
            return Outcome.refused(text, "alert.problem.webhook_refused")
        return Outcome.transient(text, "alert.problem.service_down")


def _retry_after(response: httpx.Response) -> float:
    try:
        return max(1.0, float(response.headers.get("retry-after", "")))
    except ValueError:
        return DEFAULT_RETRY_AFTER_S
