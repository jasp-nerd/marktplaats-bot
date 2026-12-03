"""Usage statistics end to end: when they are sent, what is in them, and switching off.

Sent to an httpx mock, never to the network.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from marktplaats_monitor import __version__, telemetry
from marktplaats_monitor.config import Settings
from marktplaats_monitor.db import Repo
from marktplaats_monitor.engine.update.detect import Install, InstallKind
from marktplaats_monitor.marktplaats.urls import SearchSpec
from marktplaats_monitor.rules import SearchDraft, SearchFilters
from marktplaats_monitor.telemetry import recorder
from marktplaats_monitor.telemetry.service import (
    HEARTBEAT_EVERY_S,
    PROJECT_KEY,
    Telemetry,
    never_here,
    switched_on,
)

INSTALLED = Install(kind=InstallKind.UV_TOOL, supervisor="launchd")


def draft(query: str, **fields: Any) -> SearchDraft:
    return SearchDraft(
        name=fields.pop("name", query),
        source_url="https://www.marktplaats.nl/q/fiets/",
        spec=fields.pop("spec", SearchSpec(query=query)),
        **fields,
    )


class Ingest:
    """Stands in for the proxy in front of PostHog."""

    def __init__(self) -> None:
        self.batches: list[dict[str, Any]] = []
        self.status = 200

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.status >= 300:
            return httpx.Response(self.status)
        self.batches.append(json.loads(request.content))
        return httpx.Response(200, json={"status": "Ok"})

    @property
    def events(self) -> list[dict[str, Any]]:
        return [event for batch in self.batches for event in batch["batch"]]

    def named(self, name: str) -> list[dict[str, Any]]:
        return [event for event in self.events if event["event"] == name]


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def ingest() -> Ingest:
    return Ingest()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def make_telemetry(
    settings: Settings, repo: Repo, ingest: Ingest, clock: Clock
) -> Callable[..., Telemetry]:
    def build(**overrides: Any) -> Telemetry:
        http = httpx.AsyncClient(transport=httpx.MockTransport(ingest.handler))
        return Telemetry(
            overrides.pop("settings", settings),
            repo,
            asyncio.Event(),
            http,
            overrides.pop("install", INSTALLED),
            environ=overrides.pop("environ", {}),
            clock=clock,
            **overrides,
        )

    return build


# --- When it is on ----------------------------------------------------------------------


def test_development_ci_and_tests_never_send(settings: Settings) -> None:
    source = Install(kind=InstallKind.SOURCE, supervisor=None)
    mock = settings.model_copy(update={"fetch_mode": "mock"})

    assert never_here(settings, source, {})
    assert never_here(mock, INSTALLED, {})
    assert never_here(settings, INSTALLED, {"CI": "true"})
    assert never_here(settings, INSTALLED, {"PYTEST_CURRENT_TEST": "x"})
    assert not never_here(settings, INSTALLED, {})


async def test_on_unless_switched_off_and_the_environment_wins(
    settings: Settings, repo: Repo
) -> None:
    assert await switched_on(settings, repo)

    await repo.state.set("telemetry", "0")
    assert not await switched_on(settings, repo)

    forced = Settings(_env_file=None, db_path=settings.db_path, telemetry=True)  # type: ignore[call-arg]
    assert await switched_on(forced, repo)


async def test_switched_off_sends_nothing(
    make_telemetry: Callable[..., Telemetry], repo: Repo, ingest: Ingest
) -> None:
    await repo.state.set("telemetry", "0")
    usage = make_telemetry()

    await usage.tick()
    telemetry.event("page_viewed", page="/")
    await usage.tick()

    assert ingest.batches == []


async def test_running_from_source_sends_nothing(
    make_telemetry: Callable[..., Telemetry], ingest: Ingest
) -> None:
    usage = make_telemetry(install=Install(kind=InstallKind.SOURCE, supervisor=None))

    await usage.tick()

    assert ingest.batches == []


# --- What is sent -----------------------------------------------------------------------


async def test_a_new_install_says_so_once_then_starts(
    make_telemetry: Callable[..., Telemetry], repo: Repo, ingest: Ingest
) -> None:
    await make_telemetry().tick()
    await make_telemetry().tick()

    assert len(ingest.named("app_installed")) == 1
    assert len(ingest.named("app_started")) == 2
    first = ingest.events[0]
    assert ingest.batches[0]["api_key"] == PROJECT_KEY
    assert first["distinct_id"] == await repo.state.get("telemetry_install_id")
    assert first["properties"]["$process_person_profile"] is False
    assert first["properties"]["$geoip_disable"] is True
    assert first["properties"]["version"] == __version__
    started = ingest.named("app_started")[0]["properties"]
    assert started["install"] == "uv-tool"
    assert started["searches"] == 0
    assert started["days_since_install"] == 0


async def test_an_existing_install_is_not_counted_as_new(
    make_telemetry: Callable[..., Telemetry], repo: Repo, ingest: Ingest
) -> None:
    await repo.searches.add(draft("fiets", interval_s=60))

    await make_telemetry().tick()

    assert ingest.named("app_installed") == []
    assert ingest.named("app_started")[0]["properties"]["days_since_install"] is None


async def test_searches_are_described_by_counts_never_their_contents(
    make_telemetry: Callable[..., Telemetry], repo: Repo, ingest: Ingest
) -> None:
    await repo.searches.add(
        draft(
            "rare gazelle",
            name="Secret hunt",
            spec=SearchSpec(site="be-nl", query="rare gazelle", l1_category_id=445),
            filters=SearchFilters(max_price_cents=20_000, exclude_terms=("kapot",)),
            interval_s=5,
        )
    )

    await make_telemetry().tick()

    started = ingest.named("app_started")[0]["properties"]
    assert started["searches"] == 1
    assert started["intervals"] == {"5": 1}
    assert started["sites"] == ["be-nl"]
    assert started["spec"] == {"query": 1, "category": 1}
    assert started["filters"] == {"max_price": 1, "exclude_terms": 1}
    # The random install id, event ids and timestamps are left out: "445" turned up inside
    # a random hex id once in a few hundred runs.
    random_keys = {"uuid", "distinct_id", "timestamp"}
    sent = json.dumps(
        [
            {key: value for key, value in event.items() if key not in random_keys}
            for batch in ingest.batches
            for event in batch["batch"]
        ]
    )
    for secret in ("rare", "gazelle", "Secret hunt", "kapot", "445", "20000"):
        assert secret not in sent


async def test_an_update_is_reported_with_both_versions(
    make_telemetry: Callable[..., Telemetry], repo: Repo, ingest: Ingest
) -> None:
    await repo.state.set("telemetry_version", "2.2.0")

    await make_telemetry().tick()

    updated = ingest.named("app_updated")
    assert updated[0]["properties"]["from_version"] == "2.2.0"
    assert updated[0]["properties"]["to_version"] == __version__


async def test_the_daily_heartbeat_carries_the_days_counts_and_survives_a_restart(
    make_telemetry: Callable[..., Telemetry], repo: Repo, ingest: Ingest, clock: Clock
) -> None:
    usage = make_telemetry()
    await usage.tick()
    telemetry.count("checks_ok", 5)
    await usage.shutdown()

    # A restart: the counts so far come back from the database.
    recorder.deactivate()
    clock.now += HEARTBEAT_EVERY_S
    usage = make_telemetry()
    await usage.tick()
    telemetry.count("checks_ok", 2)
    await usage.tick()

    heartbeats = ingest.named("app_heartbeat")
    assert len(heartbeats) == 1
    assert heartbeats[0]["properties"]["counters"]["checks_ok"] == 5
    assert heartbeats[0]["properties"]["period_s"] == HEARTBEAT_EVERY_S
    clock.now += HEARTBEAT_EVERY_S
    await usage.tick()
    assert ingest.named("app_heartbeat")[1]["properties"]["counters"]["checks_ok"] == 2


async def test_firsts_are_sent_once_with_the_time_since_installing(
    make_telemetry: Callable[..., Telemetry], ingest: Ingest, clock: Clock
) -> None:
    usage = make_telemetry()
    await usage.tick()
    clock.now += 90
    telemetry.milestone("first_alert", channel="telegram")
    await usage.tick()
    telemetry.milestone("first_alert", channel="telegram")
    await usage.tick()

    firsts = ingest.named("first_alert")
    assert len(firsts) == 1
    assert firsts[0]["properties"]["seconds_since_install"] == 90
    assert firsts[0]["properties"]["channel"] == "telegram"


async def test_a_failed_send_is_retried_later_and_a_refused_one_dropped(
    make_telemetry: Callable[..., Telemetry], ingest: Ingest, clock: Clock
) -> None:
    usage = make_telemetry()
    ingest.status = 503
    await usage.tick()
    assert ingest.batches == []

    ingest.status = 200
    await usage.tick()  # still waiting out the pause
    assert ingest.batches == []
    clock.now += 120
    await usage.tick()
    assert ingest.named("app_started")

    ingest.status = 400
    telemetry.event("page_viewed", page="/")
    await usage.tick()
    ingest.status = 200
    clock.now += 120
    await usage.tick()
    assert ingest.named("page_viewed") == []


async def test_switching_off_in_the_dashboard_stops_at_once(
    make_telemetry: Callable[..., Telemetry], repo: Repo, ingest: Ingest
) -> None:
    from marktplaats_monitor.telemetry.service import set_switch  # noqa: PLC0415

    usage = make_telemetry()
    await usage.tick()
    sent = len(ingest.events)
    telemetry.event("page_viewed", page="/")

    await set_switch(repo, False)
    await usage.tick()
    telemetry.event("page_viewed", page="/")
    await usage.tick()

    assert len(ingest.events) == sent


async def test_switching_off_and_on_again_before_a_send_records_again(
    make_telemetry: Callable[..., Telemetry], repo: Repo
) -> None:
    from marktplaats_monitor.telemetry.service import set_switch  # noqa: PLC0415

    usage = make_telemetry()
    await usage.tick()
    await set_switch(repo, False)
    await set_switch(repo, True)

    await usage.tick()

    assert recorder.is_active()
