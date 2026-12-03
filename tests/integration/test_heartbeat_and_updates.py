"""The heartbeat's outside ping, what "alive" means, and the update check."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable

import httpx

from marktplaats_monitor.db import Database, Repo
from marktplaats_monitor.db.models import Decision
from marktplaats_monitor.engine import health
from marktplaats_monitor.engine.health import HEARTBEAT_STALE_S, Heartbeat
from marktplaats_monitor.engine.update import releases
from marktplaats_monitor.marktplaats.urls import SearchSpec
from marktplaats_monitor.rules import SearchDraft

NOW = 1_780_000_000


async def checked_search(repo: Repo, *, at: int, interval_s: int = 5) -> int:
    search_id = await repo.searches.add(
        SearchDraft(name="x", source_url="u", spec=SearchSpec(query="fiets"), interval_s=interval_s)
    )
    search = await repo.searches.get(search_id)
    assert search is not None
    await repo.listings.record_check(search, list[Decision](), at=at, window_from_ms=None)
    return search_id


def recording_client(
    respond: Callable[[httpx.Request], httpx.Response],
) -> tuple[httpx.AsyncClient, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return respond(request)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler)), seen


async def test_a_heartbeat_pings_the_health_check_url(repo: Repo) -> None:
    await repo.settings.update(healthcheck_url="https://hc-ping.com/abc")
    http, seen = recording_client(lambda _: httpx.Response(200))

    await Heartbeat(repo, http=http).beat()

    assert [str(request.url) for request in seen] == ["https://hc-ping.com/abc"]


async def test_a_failing_ping_does_not_stop_the_heartbeat(repo: Repo) -> None:
    await repo.settings.update(healthcheck_url="https://hc-ping.com/abc")

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    http, _ = recording_client(refuse)

    await Heartbeat(repo, http=http).beat()

    assert await health.is_alive(repo)


async def test_no_url_means_no_ping(repo: Repo) -> None:
    http, seen = recording_client(lambda _: httpx.Response(200))

    await Heartbeat(repo, http=http).beat()

    assert seen == []


async def test_a_locked_database_skips_a_beat_instead_of_killing_the_process(
    repo: Repo, db: Database
) -> None:
    """A backup tool or the CLI holding the lock used to take the whole app down."""
    await db.execute("PRAGMA busy_timeout = 0")
    blocker = sqlite3.connect(db.path, isolation_level=None)
    blocker.execute("BEGIN EXCLUSIVE")
    try:
        await Heartbeat(repo).beat()
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()

    assert await repo.state.heartbeat_at() is None


def release(tag: str) -> Callable[[httpx.Request], httpx.Response]:
    return lambda _: httpx.Response(200, text=json.dumps({"tag_name": tag}))


async def test_the_update_check_stores_the_latest_release(repo: Repo) -> None:
    http, _ = recording_client(release("v9.1.0"))

    await releases.check_for_update(repo, http, now=1_000_000)

    assert await releases.latest_version(repo) == "9.1.0"
    assert releases.is_newer("9.1.0")


async def test_the_update_check_asks_at_most_once_a_day(repo: Repo) -> None:
    http, seen = recording_client(release("v9.1.0"))

    await releases.check_for_update(repo, http, now=1_000_000)
    await releases.check_for_update(repo, http, now=1_000_000 + 3600)

    assert len(seen) == 1


async def test_the_update_check_can_be_turned_off(repo: Repo) -> None:
    await repo.settings.update(update_check=False)
    http, seen = recording_client(release("v9.1.0"))

    await releases.check_for_update(repo, http, now=1_000_000)

    assert seen == []


async def test_automatic_updates_still_ask_with_the_check_turned_off(repo: Repo) -> None:
    """Auto-update installs what the check finds; off, it waited for nothing forever."""
    await repo.settings.update(update_check=False)
    await repo.settings.update(auto_update=True)
    http, _ = recording_client(release("v9.1.0"))

    await releases.check_for_update(repo, http, now=1_000_000)

    assert await releases.latest_version(repo) == "9.1.0"


async def test_a_github_error_is_not_a_crash(repo: Repo) -> None:
    http, _ = recording_client(lambda _: httpx.Response(404, text="Not Found"))

    await releases.check_for_update(repo, http, now=1_000_000)

    assert await releases.latest_version(repo) is None


def test_version_comparison() -> None:
    assert releases.is_newer("v0.2.0", current="0.1.9")
    assert not releases.is_newer("0.1.0", current="0.1.0")
    assert not releases.is_newer("nightly", current="0.1.0")


async def test_alive_needs_a_fresh_heartbeat_and_checks_still_being_made(repo: Repo) -> None:
    await checked_search(repo, at=NOW)
    await repo.state.heartbeat(at=NOW + 60)

    assert await health.is_alive(repo, now=NOW + 60)
    assert not await health.is_alive(repo, now=NOW + 60 + HEARTBEAT_STALE_S)


async def test_a_process_that_beats_but_no_longer_checks_is_not_alive(repo: Repo) -> None:
    """The heartbeat alone proved only that the process existed, not that it worked."""
    await checked_search(repo, at=NOW)
    await repo.state.heartbeat(at=NOW + 3600)

    assert not await health.is_alive(repo, now=NOW + 3600)


async def test_no_ping_while_the_searches_are_not_being_checked(repo: Repo) -> None:
    await checked_search(repo, at=NOW)
    await repo.settings.update(healthcheck_url="https://hc-ping.com/abc")
    http, seen = recording_client(lambda _: httpx.Response(200))

    progressing = await Heartbeat(repo, http=http, clock=lambda: NOW + 3600).beat()

    assert (progressing, seen) == (False, [])


async def test_a_long_backoff_is_not_mistaken_for_a_hang(repo: Repo) -> None:
    search_id = await checked_search(repo, at=NOW)
    await repo.searches.record_failure(
        search_id, kind="blocked", error="403", backoff_until=NOW + 600, at=NOW
    )

    snapshot = await health.snapshot(repo, now=NOW + 500)

    assert snapshot.progressing
    assert snapshot.searches[0].status == "backing_off"


async def test_health_says_in_words_when_the_budget_stretched_a_search(repo: Repo) -> None:
    search_id = await checked_search(repo, at=NOW)
    await repo.searches.set_effective_intervals({search_id: 8.0})

    [search] = (await health.snapshot(repo, now=NOW + 1)).searches

    assert search.interval_s == 8.0
    assert search.describe("en") == (
        "Working, every 8 s. (Set to 5 s; with this many searches the app checks a little "
        "less often to stay unblocked.)"
    )
