"""How the poller behaves when things go wrong.

These are the cases that decide whether the app survives a week unattended, so they run
against the real poller, session manager and database rather than stand-ins.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import pytest

from tests.conftest import ScriptedTransport
from marktplaats_monitor.config import Settings
from marktplaats_monitor.db.repo import Repo
from marktplaats_monitor.engine import poller as poller_module
from marktplaats_monitor.engine.poller import Poller
from marktplaats_monitor.telemetry import recorder
from marktplaats_monitor.marktplaats.client import VintedClient
from marktplaats_monitor.marktplaats.proxies import ProxyRotation
from marktplaats_monitor.marktplaats.session import SessionManager
from marktplaats_monitor.marktplaats.transport import Response, TransportPool


async def make_poller(
    transport: ScriptedTransport,
    repo: Repo,
    settings: Settings,
    *,
    db: Any,
    max_total_price: str | None = None,
) -> tuple[Poller, asyncio.Event]:
    query_id = await repo.add_query(
        name="test search",
        url="https://www.vinted.fr/catalog?search_text=nike",
        tld="fr",
        params={"search_text": "nike", "order": "newest_first"},
        poll_interval_s=60,
        max_total_price=Decimal(max_total_price) if max_total_price else None,
    )
    query = await repo.get_query(query_id)
    assert query is not None
    return poller_for(query, transport, repo, settings, db=db)


def poller_for(
    query: Any,
    transport: ScriptedTransport,
    repo: Repo,
    settings: Settings,
    *,
    db: Any,
) -> tuple[Poller, asyncio.Event]:
    """Build a poller over an existing search, as a restarted process would."""
    sessions = SessionManager(db, transport)
    client = VintedClient(transport, sessions)
    work = asyncio.Event()
    poller = Poller(
        query,
        repo=repo,
        client=client,
        sessions=sessions,
        settings=settings,
        stop=asyncio.Event(),
        work_available=work,
    )
    return poller, work


async def test_empty_results_are_a_success_not_a_failure(
    transport: ScriptedTransport, repo: Repo, settings: Settings, db: Any
) -> None:
    poller, work = await make_poller(transport, repo, settings, db=db)
    transport.queue_catalog([])

    delay = await poller.tick()

    state = await repo.get_state(poller.query.id)
    assert state.last_status == "ok"
    assert state.last_success_at is not None
    assert await repo.outbox_depth() == 0
    assert not work.is_set()
    assert delay >= settings.poll_default_interval_s


async def test_first_check_records_without_announcing(
    transport: ScriptedTransport,
    repo: Repo,
    settings: Settings,
    db: Any,
    make_item: Callable[..., dict[str, Any]],
) -> None:
    poller, work = await make_poller(transport, repo, settings, db=db)
    destination_id = await repo.add_destination(kind="webhook", name="test", config={"url": "x"})
    await repo.route(poller.query.id, destination_id)

    now = int(time.time())
    transport.queue_catalog([make_item(i, photo_ts=now - i) for i in range(1, 6)])

    await poller.tick()

    assert await repo.outbox_depth() == 0, "a new search must not replay the catalog"
    assert len(await repo.known_item_ids([1, 2, 3, 4, 5])) == 5, "but it must remember them"
    assert not work.is_set()


async def test_first_check_in_newest_mode_announces_exactly_one(
    transport: ScriptedTransport,
    repo: Repo,
    settings: Settings,
    db: Any,
    make_item: Callable[..., dict[str, Any]],
) -> None:
    """A regression guard.

    The whole page has to be recorded so none of it is ever mistaken for new, but only one
    listing may be announced. Queueing a notification per recorded listing is exactly the
    opening flood this mode exists to avoid, and it is an easy mistake to make because the
    two lists differ only here.
    """
    poller, _ = await make_poller(
        transport, repo, settings.model_copy(update={"first_run_mode": "newest"}), db=db
    )
    destination_id = await repo.add_destination(kind="webhook", name="test", config={"url": "x"})
    await repo.route(poller.query.id, destination_id)

    now = int(time.time())
    # Includes listings far outside the freshness window, as a real first page does.
    # Listing ids rise with upload time, so the highest id is the newest.
    transport.queue_catalog([make_item(i, photo_ts=now - (31 - i) * 3600) for i in range(1, 31)])

    await poller.tick()

    assert await repo.outbox_depth() == 1
    assert len(await repo.known_item_ids(list(range(1, 31)))) == 30

    queued = await repo.claim_batch(destination_id, 50)
    assert [n.item.item_id for n in queued] == [30], "the newest listing, and only that"


async def test_only_listings_newer_than_the_last_check_are_announced(
    transport: ScriptedTransport,
    repo: Repo,
    settings: Settings,
    db: Any,
    make_item: Callable[..., dict[str, Any]],
) -> None:
    poller, work = await make_poller(transport, repo, settings, db=db)
    destination_id = await repo.add_destination(kind="webhook", name="test", config={"url": "x"})
    await repo.route(poller.query.id, destination_id)

    now = int(time.time())
    transport.queue_catalog([make_item(1, photo_ts=now - 300)])
    await poller.tick()
    assert await repo.outbox_depth() == 0

    # The same listing again, plus one genuinely new one.
    transport.queue_catalog([make_item(2, photo_ts=now - 10), make_item(1, photo_ts=now - 300)])
    await poller.tick()

    assert await repo.outbox_depth() == 1
    assert work.is_set()


async def test_a_blocked_request_backs_off_and_replaces_the_session(
    transport: ScriptedTransport, repo: Repo, settings: Settings, db: Any
) -> None:
    poller, _ = await make_poller(transport, repo, settings, db=db)
    transport.queue_status(403, "Forbidden")
    homepage_visits_before = sum(1 for r in transport.requests if "/api/v2/" not in r["url"])

    delay = await poller.tick()

    state = await repo.get_state(poller.query.id)
    assert state.last_status == "http_403"
    assert state.count_403 == 1
    assert delay > settings.poll_default_interval_s, "a block must slow us down, not speed us up"

    homepage_visits_after = sum(1 for r in transport.requests if "/api/v2/" not in r["url"])
    assert homepage_visits_after > homepage_visits_before, (
        "being refused should start a fresh session rather than reuse the refused one"
    )

    # And the search keeps running rather than dying.
    transport.queue_catalog([])
    assert await poller.tick() > 0
    assert (await repo.get_state(poller.query.id)).last_status == "ok"


async def test_a_blocked_proxy_is_set_aside_and_the_next_one_is_used(
    transport: ScriptedTransport, repo: Repo, settings: Settings, db: Any, tmp_path: Any
) -> None:
    proxy_file = tmp_path / "proxies.txt"
    proxy_file.write_text("http://one.test\nhttp://two.test")
    rotation = ProxyRotation.from_file(proxy_file)

    query_id = await repo.add_query(
        name="proxied",
        url="https://www.vinted.fr/catalog?search_text=x",
        tld="fr",
        params={"search_text": "x"},
        poll_interval_s=60,
    )
    query = await repo.get_query(query_id)
    assert query is not None

    sessions = SessionManager(db, TransportPool(lambda _proxy: transport), proxies=rotation)
    poller = Poller(
        query,
        repo=repo,
        client=VintedClient(None, sessions),
        sessions=sessions,
        settings=settings,
        stop=asyncio.Event(),
    )

    transport.queue_status(403, "Forbidden")
    await poller.tick()

    assert rotation.available() == 1, "the route that was refused should sit out"


async def test_backoff_grows_with_repeated_blocks(
    transport: ScriptedTransport, repo: Repo, settings: Settings, db: Any
) -> None:
    poller, _ = await make_poller(transport, repo, settings, db=db)

    delays = []
    for _ in range(3):
        transport.queue_status(403, "Forbidden")
        delays.append(await poller.tick())

    assert delays[0] < delays[1] < delays[2]


async def test_waking_up_ends_a_long_backoff_and_starts_the_ladder_over(
    transport: ScriptedTransport,
    repo: Repo,
    settings: Settings,
    db: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After a laptop slept, its searches sat out a sixteen-minute backoff on a network
    that was working again."""
    monkeypatch.setattr(poller_module, "_WAKE_SPREAD_S", 0.0)
    poller, _ = await make_poller(transport, repo, settings, db=db)
    poller._woke = woke = asyncio.Event()
    for _ in range(4):
        transport.queue_status(403, "Forbidden")
        await poller.tick()
    waiting = asyncio.create_task(poller._wait(900))
    await asyncio.sleep(0.01)  # settled into its wait

    woke.set()
    woke.clear()
    await asyncio.wait_for(waiting, 1)
    transport.queue_status(403, "Forbidden")

    assert await poller.tick() < 2 * 60 * 1.15


async def test_rate_limiting_waits_exactly_as_long_as_asked(
    transport: ScriptedTransport, repo: Repo, settings: Settings, db: Any
) -> None:
    poller, _ = await make_poller(transport, repo, settings, db=db)
    transport.queue_status(429, "slow down", **{"retry-after": "42"})

    delay = await poller.tick()

    assert delay == 42.0
    state = await repo.get_state(poller.query.id)
    assert state.count_429 == 1
    assert await db.fetch_one("SELECT 1 FROM sessions WHERE tld = 'fr'") is not None, (
        "a rate limit is not a reason to throw away a working session"
    )


async def test_an_expired_token_is_replaced_and_the_next_check_works(
    transport: ScriptedTransport,
    repo: Repo,
    settings: Settings,
    db: Any,
    make_item: Callable[..., dict[str, Any]],
) -> None:
    poller, _ = await make_poller(transport, repo, settings, db=db)

    # Vinted reports this inside a 200 body as well as with a 401.
    transport.queue(_json_response({"code": 100, "message": "invalid_authentication_token"}))
    delay = await poller.tick()

    assert (await repo.get_state(poller.query.id)).last_status == "http_401"
    assert delay <= 60, "a stale token should be retried promptly, not backed off"
    assert await db.fetch_one("SELECT 1 FROM sessions WHERE tld = 'fr'") is None

    transport.queue_catalog([make_item(1, photo_ts=int(time.time()))])
    await poller.tick()
    assert (await repo.get_state(poller.query.id)).last_status == "ok"


async def test_a_refused_homepage_backs_off_instead_of_crashing(
    transport: ScriptedTransport, repo: Repo, settings: Settings, db: Any
) -> None:
    """A 403 on the homepage used to escape the check and kill the search's task."""
    poller, _ = await make_poller(transport, repo, settings, db=db)
    for _ in range(3):
        transport.queue_root(Response(status_code=403, text="", headers={}, cookies={}))

    delays = [await poller.tick() for _ in range(3)]

    assert delays[0] > settings.poll_default_interval_s
    assert delays[0] < delays[1] < delays[2]


async def test_a_refused_homepage_is_loaded_once_per_check(
    transport: ScriptedTransport, repo: Repo, settings: Settings, db: Any
) -> None:
    poller, _ = await make_poller(transport, repo, settings, db=db)
    for _ in range(2):
        transport.queue_root(Response(status_code=403, text="", headers={}, cookies={}))

    await poller.tick()

    assert [r["url"] for r in transport.requests if "/svc-" not in r["url"]] == [
        "https://www.vinted.fr/"
    ]


async def test_tokens_that_keep_being_rejected_back_off(
    transport: ScriptedTransport, repo: Repo, settings: Settings, db: Any
) -> None:
    poller, _ = await make_poller(transport, repo, settings, db=db)
    for _ in range(4):
        transport.queue_status(401, "")

    delays = [await poller.tick() for _ in range(4)]

    assert delays[:2] == [5.0, 5.0]
    assert delays[2] > settings.poll_default_interval_s
    assert delays[3] > delays[2]


async def test_a_response_that_is_not_a_catalog_is_reported_not_announced(
    transport: ScriptedTransport, repo: Repo, settings: Settings, db: Any
) -> None:
    poller, work = await make_poller(transport, repo, settings, db=db)
    transport.queue_status(200, "<html>are you a robot?</html>")

    await poller.tick()

    state = await repo.get_state(poller.query.id)
    assert state.last_status == "malformed"
    assert state.last_error is not None
    assert await repo.outbox_depth() == 0
    assert not work.is_set()


async def test_listings_over_the_total_price_limit_are_skipped(
    transport: ScriptedTransport,
    repo: Repo,
    settings: Settings,
    db: Any,
    make_item: Callable[..., dict[str, Any]],
) -> None:
    poller, _ = await make_poller(transport, repo, settings, db=db, max_total_price="20")
    destination_id = await repo.add_destination(kind="webhook", name="test", config={"url": "x"})
    await repo.route(poller.query.id, destination_id)

    now = int(time.time())
    transport.queue_catalog([make_item(1, photo_ts=now - 600)])
    await poller.tick()

    # 18.00 asking price becomes 20.50 with buyer protection, which is over the limit even
    # though Vinted's own price filter would have let it through.
    transport.queue_catalog(
        [make_item(2, photo_ts=now, price="18.0"), make_item(3, photo_ts=now, price="10.0")]
    )
    await poller.tick()

    queued = await repo.claim_batch(destination_id, 10)
    assert [n.item.item_id for n in queued] == [3]


async def test_a_restart_does_not_resend_what_was_already_sent(
    transport: ScriptedTransport,
    repo: Repo,
    settings: Settings,
    db: Any,
    make_item: Callable[..., dict[str, Any]],
) -> None:
    poller, _ = await make_poller(transport, repo, settings, db=db)
    destination_id = await repo.add_destination(kind="webhook", name="test", config={"url": "x"})
    await repo.route(poller.query.id, destination_id)

    now = int(time.time())
    transport.queue_catalog([make_item(1, photo_ts=now - 500)])
    await poller.tick()

    transport.queue_catalog([make_item(2, photo_ts=now - 5)])
    await poller.tick()
    first_batch = await repo.claim_batch(destination_id, 10)
    await repo.mark_sent([n.outbox_id for n in first_batch])

    # A fresh poller over the same database, as if the process had restarted.
    restarted, _ = poller_for(poller.query, transport, repo, settings, db=db)
    transport.queue_catalog([make_item(2, photo_ts=now - 5)])
    await restarted.tick()

    assert await repo.outbox_depth() == 0


def _json_response(payload: dict[str, Any]) -> Response:
    return Response(status_code=200, text=json.dumps(payload), headers={}, cookies={})


@pytest.mark.parametrize("status", [500, 502, 503])
async def test_server_errors_are_transient(
    transport: ScriptedTransport, repo: Repo, settings: Settings, db: Any, status: int
) -> None:
    poller, _ = await make_poller(transport, repo, settings, db=db)
    transport.queue_status(status, "oops")

    delay = await poller.tick()

    assert delay > 0
    assert (await repo.get_state(poller.query.id)).last_status == "network"


async def test_checks_and_blocks_are_counted_for_the_usage_statistics(
    transport: ScriptedTransport,
    repo: Repo,
    settings: Settings,
    db: Any,
    make_item: Callable[..., dict[str, Any]],
) -> None:
    recorder.activate()
    poller, _ = await make_poller(transport, repo, settings, db=db)
    transport.queue_status(403, "Forbidden")
    await poller.tick()
    now = int(time.time())
    transport.queue_catalog([make_item(1, photo_ts=now), make_item(2, photo_ts=now)])
    await poller.tick()

    counters, timings = recorder.take_totals()

    assert counters["checks_blocked"] == 1
    assert counters["checks_ok"] == 1
    assert counters["items_seen"] == 2
    assert timings["block_minutes"]["count"] == 1
    assert timings["vinted_search_ms"]["count"] == 2
