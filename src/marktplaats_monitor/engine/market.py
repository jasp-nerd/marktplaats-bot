"""What the engine asks of Marktplaats (three reads, so tests can stand in for the client),
and the client as this copy is configured to build it."""

from __future__ import annotations

from typing import Protocol

from marktplaats_monitor.config import Settings
from marktplaats_monitor.marktplaats.client import MarktplaatsClient, SearchPage
from marktplaats_monitor.marktplaats.models import Listing, ListingDetail, SiteKey
from marktplaats_monitor.marktplaats.transport import Transport, build_transport
from marktplaats_monitor.marktplaats.urls import SearchSpec


class MarketClient(Protocol):
    """The part of `MarktplaatsClient` the engine uses."""

    async def search(
        self, spec: SearchSpec, *, since_ms: int | None, offset: int = 0
    ) -> SearchPage: ...

    async def listing(self, site: SiteKey, item_id: str) -> ListingDetail: ...

    async def seller_listings(self, site: SiteKey, seller_id: int) -> list[Listing]: ...


def build_client(settings: Settings) -> tuple[MarktplaatsClient, Transport]:
    """The Marktplaats client as configured: live or replaying, direct or through a proxy.

    Its own per-host pace is the same budget the engine keeps (engine/pacing.py): a safety
    net, so nothing that bypasses the engine can reach the firewall as a burst either.
    """
    transport = build_transport(
        impersonate=settings.http_impersonate,
        timeout=settings.request_timeout_s,
        proxy=settings.proxy,
        mock_dir=settings.mock_scenario_dir if settings.fetch_mode == "mock" else None,
    )
    client = MarktplaatsClient(
        transport, requests_per_s=settings.max_requests_per_s, keep_raw=settings.keep_raw_json
    )
    return client, transport
