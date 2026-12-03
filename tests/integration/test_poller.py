"""One check: what counts as new, what is announced, and what is only recorded."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from marktplaats_monitor.db import Repo
from marktplaats_monitor.db.models import Search, SearchState
from marktplaats_monitor.engine.pacing import Pacer
from marktplaats_monitor.engine.poller import (
    CATCH_UP_SILENT_AFTER_S,
    MAX_PAGES,
    Poller,
    Refused,
    interval_of,
    window_start,
)
from marktplaats_monitor.marktplaats.errors import BlockedError
from marktplaats_monitor.marktplaats.models import ListingDetail
from marktplaats_monitor.marktplaats.urls import SearchSpec
from marktplaats_monitor.rules import SearchDraft, SearchFilters
from tests.fakes import SPEC, FakeClient, FakeClock, listing, listings

# --- The offeredSince window ---------------------------------------------------------

NOW = 1_780_000_000.0


def test_the_window_reaches_back_ten_minutes_at_least() -> None:
    assert window_start(NOW, interval_s=5, last_success_at=int(NOW) - 5) == NOW - 600


def test_a_slow_search_looks_back_three_intervals() -> None:
    assert window_start(NOW, interval_s=600, last_success_at=int(NOW) - 600) == NOW - 1800


def test_after_a_gap_the_window_covers_everything_since_the_last_good_check() -> None:
    assert window_start(NOW, interval_s=5, last_success_at=int(NOW) - 7200) == NOW - 7200


def test_the_window_never_reaches_back_more_than_a_day() -> None:
    assert window_start(NOW, interval_s=5, last_success_at=int(NOW) - 5 * 86_400) == NOW - 86_400


def test_a_daily_search_looks_back_over_its_whole_late_interval() -> None:
    """Checked a little later than a day after the last (the scheduler's jitter), a daily
    search must still ask for everything since then, or the extra minutes go unjudged."""
    late = int(86_400 * 1.05)
    assert window_start(NOW, interval_s=86_400, last_success_at=int(NOW) - late) <= NOW - late


# --- Checks --------------------------------------------------------------------------


class Setup:
    def __init__(self, repo: Repo, client: FakeClient, clock: FakeClock) -> None:
        self.repo = repo
        self.client = client
        self.clock = clock
        self.poller = Poller(
            repo=repo,
            client=client,
            pacer=Pacer(1000.0, clock=clock),
            default_timezone="UTC",
            clock=clock,
        )

    async def search(self, spec: SearchSpec = SPEC, **fields: Any) -> Search:
        filters = SearchFilters(**fields.pop("filters", {}))
        draft = SearchDraft(
            name=fields.pop("name", "Fietsen"),
            source_url="https://www.marktplaats.nl/q/fiets/",
            spec=spec,
            filters=filters,
            **fields,
        )
        searches = await self.repo.searches.all()
        if any(s.spec_key == draft.spec_key for s in searches):
            search_id = await self.repo.searches.duplicate(
                next(s.id for s in searches if s.spec_key == draft.spec_key)
            )
            assert search_id is not None
            await self.repo.searches.update(search_id, draft)
            await self.repo.searches.set_paused(search_id, False)
        else:
            search_id = await self.repo.searches.add(draft)
        found = await self.repo.searches.get(search_id)
        assert found is not None
        return found

    async def check(self, *searches: Search) -> Any:
        states = {s.id: await self.repo.searches.state(s.id) for s in searches}
        outcome = await self.poller.check(list(searches), states)
        self.clock.advance(5)
        return outcome

    async def outbox(self) -> list[dict[str, Any]]:
        rows = await self.repo.db.fetch_all(
            "SELECT kind, dedup_key, destination_id, silent, next_attempt_at, status "
            "FROM outbox ORDER BY id"
        )
        return [dict(row) for row in rows]


@pytest.fixture
async def setup(repo: Repo) -> Setup:
    await repo.destinations.add(kind="webhook", name="hook", config={"url": "https://e.x/h"})
    return Setup(repo, FakeClient(), FakeClock())


async def test_the_first_check_records_what_is_there_and_announces_nothing(setup: Setup) -> None:
    search = await setup.search()
    setup.client.add(*listings([1, 2, 3]))

    outcome = await setup.check(search)

    assert (outcome.queued, outcome.new[search.id]) == (0, 3)
    assert await setup.outbox() == []
    assert len(await setup.repo.listings.seen(search.id, ["nl:m1", "nl:m2", "nl:m3"])) == 3


async def test_after_the_first_check_a_new_listing_is_announced_once(setup: Setup) -> None:
    search = await setup.search()
    setup.client.add(listing(1))
    await setup.check(search)
    setup.client.add(listing(2))

    assert (await setup.check(search)).queued == 1
    assert (await setup.check(search)).queued == 0
    assert [row["dedup_key"] for row in await setup.outbox()] == ["nl:m2"]


async def test_a_first_run_sample_sends_the_newest_match(setup: Setup) -> None:
    search = await setup.search(first_run_sample=True, filters={"exclude_terms": ["kapot"]})
    setup.client.add(listing(1), listing(2), listing(3, title="Fiets kapot"))

    await setup.check(search)

    assert [row["dedup_key"] for row in await setup.outbox()] == ["nl:m2"]


async def test_each_request_asks_only_for_the_window(setup: Setup) -> None:
    search = await setup.search()

    await setup.check(search)

    call = setup.client.searches[0]
    assert call.since_ms == int((setup.clock.now - 5 - 600) * 1000)
    assert call.offset == 0


async def test_a_check_after_a_long_gap_records_without_announcing(setup: Setup) -> None:
    search = await setup.search()
    await setup.check(search)
    setup.clock.advance(CATCH_UP_SILENT_AFTER_S + 60)
    setup.client.add(listing(9))

    assert (await setup.check(search)).queued == 0
    assert setup.client.searches[-1].since_ms is not None
    assert setup.client.searches[-1].since_ms <= int((setup.clock.now - 5 - 3600) * 1000)


@pytest.mark.parametrize("interval_s", [3600, 86_400])
async def test_a_slow_search_announces_what_its_next_check_finds(
    setup: Setup, interval_s: int
) -> None:
    """An hourly or daily search's ordinary check, a little late as the scheduler's jitter
    makes it, is not a gap after which listings are only recorded."""
    search = await setup.search(interval_s=interval_s)
    await setup.check(search)
    setup.clock.advance(interval_s * 1.05)
    setup.client.add(listing(9))

    assert (await setup.check(search)).queued == 1


async def test_after_a_long_gap_one_message_says_how_many_matches_came_in(
    setup: Setup,
) -> None:
    search = await setup.search(filters={"exclude_terms": ["kapot"]})
    await setup.check(search)
    setup.clock.advance(CATCH_UP_SILENT_AFTER_S + 60)
    setup.client.add(listing(7), listing(8, title="Fiets kapot"), listing(9))

    await setup.check(search)

    [row] = await setup.repo.db.fetch_all("SELECT kind, payload_json FROM outbox")
    assert (row["kind"], json.loads(row["payload_json"])) == (
        "summary",
        {"search_id": search.id, "count": 2, "keys": ["nl:m9", "nl:m7"], "reason": "catch_up"},
    )


async def test_a_catch_up_during_quiet_hours_is_told_when_they_end(setup: Setup) -> None:
    hour = int(setup.clock.now // 3600 % 24)
    search = await setup.search(
        filters={"quiet_start": f"{hour:02d}:00", "quiet_end": f"{(hour + 3) % 24:02d}:00"}
    )
    await setup.check(search)
    setup.clock.advance(CATCH_UP_SILENT_AFTER_S + 60)
    setup.client.add(listing(9))

    await setup.check(search)

    [row] = await setup.outbox()
    assert (row["kind"], row["next_attempt_at"] % 3600) == ("summary", 0)
    assert row["next_attempt_at"] > setup.clock.now


async def test_a_muted_search_says_nothing_about_a_catch_up(setup: Setup) -> None:
    search = await setup.search()
    await setup.check(search)
    await setup.repo.searches.mute(search.id, int(setup.clock.now) + 86_400)
    muted = await setup.repo.searches.get(search.id)
    assert muted is not None
    setup.clock.advance(CATCH_UP_SILENT_AFTER_S + 60)
    setup.client.add(listing(9))

    await setup.check(muted)

    assert await setup.outbox() == []


async def test_pages_are_followed_while_they_hold_unseen_listings(setup: Setup) -> None:
    search = await setup.search()
    await setup.check(search)
    setup.client.add(*listings(range(1, 66)))

    outcome = await setup.check(search)

    assert [call.offset for call in setup.client.searches[1:]] == [0, 30, 60]
    assert outcome.queued == 65


async def test_paging_stops_at_a_page_with_nothing_unseen(setup: Setup) -> None:
    search = await setup.search()
    setup.client.add(*listings(range(1, 61)))
    await setup.check(search)
    calls = len(setup.client.searches)
    setup.client.add(listing(100))

    await setup.check(search)

    # Page one has the new listing, so page two is read; it holds nothing new: stop.
    assert [call.offset for call in setup.client.searches[calls:]] == [0, 30]


async def test_paging_stops_when_the_total_is_reached(setup: Setup) -> None:
    search = await setup.search()
    setup.client.add(*listings(range(1, 11)))

    await setup.check(search)

    assert len(setup.client.searches) == 1


async def test_a_flood_is_cut_off_at_the_page_limit(setup: Setup) -> None:
    search = await setup.search()
    await setup.check(search)
    setup.client.add(*listings(range(1, 400)))

    outcome = await setup.check(search)

    assert outcome.pages == MAX_PAGES


async def test_identical_searches_share_a_request_and_keep_their_own_seen_sets(
    setup: Setup,
) -> None:
    cheap = await setup.search(name="Goedkoop", filters={"max_price_cents": 5_000})
    any_price = await setup.search(name="Alles")
    await setup.check(cheap, any_price)
    calls = len(setup.client.searches)
    setup.client.add(listing(1, price_cents=3_000), listing(2, price_cents=9_000))

    outcome = await setup.check(cheap, any_price)

    assert len(setup.client.searches) == calls + 1
    # m1 matched both, but a destination hears about a listing once.
    assert outcome.queued == 2
    assert sorted(row["dedup_key"] for row in await setup.outbox()) == ["nl:m1", "nl:m2"]
    rejections = await setup.repo.feed.rejections(cheap.id)
    assert [(r.dedup_key, r.reason) for r in rejections] == [("nl:m2", "over_budget")]


async def test_a_listing_page_is_read_only_when_a_filter_needs_it(setup: Setup) -> None:
    plain = await setup.search(name="Plain")
    await setup.check(plain)
    setup.client.add(listing(1))
    await setup.check(plain)
    assert setup.client.detail_reads == []

    careful = await setup.search(
        spec=SearchSpec(site="nl", query="racefiets"), filters={"seller_min_age_days": 30}
    )
    await setup.check(careful)
    setup.client.add(listing(2))
    await setup.check(careful)

    assert setup.client.detail_reads == ["m2"]


async def test_a_young_seller_is_skipped_with_the_reason(setup: Setup) -> None:
    search = await setup.search(filters={"seller_min_age_days": 30})
    await setup.check(search)
    setup.client.add(listing(1))
    setup.client.details["m1"] = ListingDetail(
        item_id="m1", site="nl", seller_since=_days_ago(setup.clock, 2)
    )

    assert (await setup.check(search)).queued == 0
    [rejection] = await setup.repo.feed.rejections(search.id)
    assert (rejection.reason, rejection.params) == ("young_account", {"days": 2, "min_days": 30})


async def test_quiet_hours_hold_alerts_until_the_window_ends(setup: Setup) -> None:
    hour = int(setup.clock.now // 3600 % 24)
    start, end = f"{hour:02d}:00", f"{(hour + 2) % 24:02d}:00"
    search = await setup.search(filters={"quiet_start": start, "quiet_end": end})
    await setup.check(search)
    setup.client.add(listing(1))

    await setup.check(search)

    [row] = await setup.outbox()
    assert setup.clock.now < row["next_attempt_at"] <= setup.clock.now + 2 * 3600
    assert row["next_attempt_at"] % 3600 == 0, "held until the window's end, on the hour"


async def test_quiet_hours_can_drop_alerts_and_say_so(setup: Setup) -> None:
    hour = int(setup.clock.now // 3600 % 24)
    search = await setup.search(
        filters={
            "quiet_start": f"{hour:02d}:00",
            "quiet_end": f"{(hour + 1) % 24:02d}:00",
            "quiet_mode": "drop",
        }
    )
    await setup.check(search)
    setup.client.add(listing(1))

    await setup.check(search)

    assert await setup.outbox() == []
    assert [r.reason for r in await setup.repo.feed.rejections(search.id)] == ["quiet_hours"]


async def test_a_muted_search_records_but_does_not_send(setup: Setup) -> None:
    search = await setup.search()
    await setup.check(search)
    await setup.repo.searches.mute(search.id, int(setup.clock.now) + 3600)
    muted = await setup.repo.searches.get(search.id)
    assert muted is not None
    setup.client.add(listing(1))

    await setup.check(muted)

    assert await setup.outbox() == []


async def test_a_refusal_records_nothing_and_says_how_long_to_wait(setup: Setup) -> None:
    search = await setup.search()
    setup.client.add(listing(1))
    setup.client.errors.append(BlockedError("403", retry_after=15))

    with pytest.raises(Refused) as refused:
        await setup.check(search)

    assert refused.value.wait_s == 15
    assert (await setup.repo.searches.state(search.id)).last_success_at is None
    assert await setup.repo.listings.seen(search.id, ["nl:m1"]) == set()


def _days_ago(clock: FakeClock, days: int) -> datetime:
    return datetime.fromtimestamp(clock.now, UTC) - timedelta(days=days)


async def test_a_check_of_a_search_edited_meanwhile_is_discarded(setup: Setup) -> None:
    """Changing what a search fetches makes its next check silent; a check of the old
    version finishing after the edit must not undo that and announce old listings."""
    search = await setup.search()
    await setup.check(search)
    setup.client.add(listing(2))
    edited = search.draft().model_copy(update={"spec": SearchSpec(site="nl", query="racefiets")})
    await setup.repo.searches.update(search.id, edited)

    await setup.check(search)

    assert await setup.outbox() == []
    assert (await setup.repo.searches.state(search.id)).last_success_at is None


def test_a_search_is_judged_by_how_often_it_is_really_checked() -> None:
    """A daily search sharing an every-five-seconds request is checked every five seconds:
    its window and its gap are those of the shared request."""
    daily = Search(
        id=1, name="Fiets", source_url="https://www.marktplaats.nl/q/fiets/", spec=SPEC,
        interval_s=86_400,
    )  # fmt: skip
    state = SearchState(search_id=1, effective_interval_s=5.0)

    assert interval_of(daily, state) == 5.0
