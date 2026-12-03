"""Watched listings and followed sellers: what changes are worth a message."""

from __future__ import annotations

import json
import time
from typing import Any

import pytest

from marktplaats_monitor.db import Repo
from marktplaats_monitor.db.models import Watch
from marktplaats_monitor.engine.pacing import PROBE_EVERY_S, Pacer
from marktplaats_monitor.engine.watcher import MAX_UPLOADS_ANNOUNCED, Watcher, listing_event
from marktplaats_monitor.marktplaats.errors import BlockedError
from marktplaats_monitor.marktplaats.models import ListingDetail
from tests.fakes import FakeClient, FakeClock, listing, listings


def watch(**fields: Any) -> Watch:
    values: dict[str, Any] = {
        "id": 1,
        "kind": "listing",
        "site": "nl",
        "target_id": "m1",
        "label": "Gazelle",
        "last_price_cents": 10_000,
        "last_price_type": "FIXED",
        "last_status": "active",
        "last_checked_at": 1,
        "next_check_at": 0,
        "last_error": None,
        "active": True,
        "route_all": True,
        "created_at": 0,
    }
    values.update(fields)
    return Watch(**values)


def page(**fields: Any) -> ListingDetail:
    values: dict[str, Any] = {"item_id": "m1", "site": "nl", "price_cents": 10_000}
    values["price_type"] = "FIXED"
    values.update(fields)
    return ListingDetail(**values)


# --- What counts as a change -----------------------------------------------------------


def test_a_lower_price_is_a_drop_with_the_old_price_and_how_much() -> None:
    assert listing_event(watch(), page(price_cents=8_000)) == (
        "price_drop",
        {"previous_price_cents": 10_000, "drop_pct": 20},
    )


def test_a_higher_price_is_not_news() -> None:
    assert listing_event(watch(), page(price_cents=12_000)) is None


def test_a_price_that_cannot_be_compared_is_not_a_drop() -> None:
    assert listing_event(watch(), page(price_type="FAST_BID", price_cents=None)) is None
    assert listing_event(watch(last_price_type="FAST_BID"), page(price_cents=5_000)) is None


@pytest.mark.parametrize(
    ("before", "now", "kind"),
    [
        ("active", "reserved", "reserved"),
        ("reserved", "active", "unreserved"),
        ("active", "gone", "gone"),
    ],
)
def test_status_changes_are_named(before: str, now: str, kind: str) -> None:
    found = listing_event(watch(last_status=before), page(status=now))

    assert found is not None
    assert found[0] == kind


def test_the_first_look_is_not_a_change() -> None:
    assert (
        listing_event(watch(last_status=None, last_price_cents=None), page(status="reserved"))
        is None
    )


# --- Running watches -------------------------------------------------------------------


class Setup:
    def __init__(self, repo: Repo) -> None:
        self.repo = repo
        self.client = FakeClient()
        # Watches are stamped with the real time when added.
        self.clock = FakeClock(time.time() + 1)
        self.pacer = Pacer(1000.0, clock=self.clock)
        self.watcher = Watcher(repo=repo, client=self.client, pacer=self.pacer, clock=self.clock)

    async def watch(self, kind: str = "listing", target: str = "m1") -> Watch:
        watch_id = await self.repo.watches.add(
            kind=kind,  # type: ignore[arg-type]
            site="nl",
            target_id=target,
            label=f"Listing {target}" if kind == "listing" else f"Seller {target}",
        )
        found = await self.repo.watches.get(watch_id)
        assert found is not None
        return found

    async def check(self, watch_id: int) -> None:
        found = await self.repo.watches.get(watch_id)
        assert found is not None
        await self.watcher.check(found)

    async def events(self) -> list[tuple[str, str]]:
        rows = await self.repo.db.fetch_all("SELECT kind, payload_json FROM outbox ORDER BY id")
        return [(row["kind"], row["payload_json"]) for row in rows]


@pytest.fixture
async def setup(repo: Repo) -> Setup:
    await repo.destinations.add(kind="webhook", name="hook", config={"url": "https://e.x/h"})
    return Setup(repo)


async def test_a_watched_listing_tells_of_a_price_drop(setup: Setup) -> None:
    watched = await setup.watch()
    setup.client.details["m1"] = page(title="Gazelle Orange", price_cents=10_000)
    await setup.check(watched.id)
    setup.client.details["m1"] = page(title="Gazelle Orange", price_cents=7_500)

    await setup.check(watched.id)

    [(kind, payload)] = await setup.events()
    assert (kind, json.loads(payload)) == (
        "price_drop",
        {"previous_price_cents": 10_000, "drop_pct": 25},
    )
    stored = await setup.repo.feed.get("nl:m1")
    assert stored is not None
    assert (stored.listing.title, stored.listing.price_cents) == ("Gazelle Orange", 7_500)


async def test_a_listing_watch_takes_the_listings_title_as_its_name(setup: Setup) -> None:
    watched = await setup.watch()
    setup.client.details["m1"] = page(title="Gazelle Orange")

    await setup.check(watched.id)

    renamed = await setup.repo.watches.get(watched.id)
    assert renamed is not None
    assert renamed.label == "Gazelle Orange"


async def test_a_gone_listing_ends_its_watch(setup: Setup) -> None:
    watched = await setup.watch()
    setup.client.details["m1"] = page()
    await setup.check(watched.id)
    setup.client.details["m1"] = page(status="gone", price_cents=None)

    await setup.check(watched.id)

    assert [kind for kind, _ in await setup.events()] == ["gone"]
    ended = await setup.repo.watches.get(watched.id)
    assert ended is not None
    assert not ended.active


async def test_a_refusal_waits_out_the_cooldown_and_keeps_the_last_state(setup: Setup) -> None:
    watched = await setup.watch()
    setup.client.details["m1"] = page()
    await setup.check(watched.id)
    setup.client.detail_errors.append(BlockedError("403"))

    await setup.check(watched.id)

    after = await setup.repo.watches.get(watched.id)
    assert after is not None
    assert (after.last_price_cents, after.last_status) == (10_000, "active")
    assert setup.pacer.blocked_for() == PROBE_EVERY_S


async def test_a_followed_seller_announces_new_listings_after_the_first_look(
    setup: Setup,
) -> None:
    followed = await setup.watch("seller", "42")
    setup.client.sellers[42] = listings([1, 2], seller_name="Fietsenmaker")
    await setup.check(followed.id)
    assert await setup.events() == []

    setup.client.sellers[42] = [listing(3), *listings([1, 2])]
    await setup.check(followed.id)
    await setup.check(followed.id)

    assert [kind for kind, _ in await setup.events()] == ["seller_upload"]


async def test_a_seller_listing_many_at_once_is_announced_only_so_far(setup: Setup) -> None:
    followed = await setup.watch("seller", "42")
    await setup.check(followed.id)
    setup.client.sellers[42] = listings(range(1, 31))

    await setup.check(followed.id)

    assert len(await setup.events()) == MAX_UPLOADS_ANNOUNCED


async def test_a_pass_checks_only_due_watches_within_the_budget(setup: Setup) -> None:
    for n in range(6):
        await setup.watch(target=f"m{n}")

    checked = await setup.watcher.run_pass()

    assert checked == 4
    assert len(setup.client.detail_reads) == 4
