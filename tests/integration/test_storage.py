"""The database's promises: alerts written once and never lost, routing that means what it
says, duplicates refused atomically, and housekeeping that keeps what is still needed."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from marktplaats_monitor.db import Repo
from marktplaats_monitor.db.models import Decision, Search
from marktplaats_monitor.db.searches import DuplicateSearchError
from marktplaats_monitor.marktplaats.urls import SearchSpec
from marktplaats_monitor.rules import SearchDraft
from tests.fakes import listing

NOW = 1_780_000_000


def draft(query: str = "fiets", **fields: Any) -> SearchDraft:
    return SearchDraft(
        name=fields.pop("name", query),
        source_url=f"https://www.marktplaats.nl/q/{query}/",
        spec=SearchSpec(query=query),
        **fields,
    )


async def search(repo: Repo, query: str = "fiets", **fields: Any) -> Search:
    found = await repo.searches.get(await repo.searches.add(draft(query, **fields)))
    assert found is not None
    return found


async def destination(repo: Repo, name: str = "hook") -> int:
    return await repo.destinations.add(
        kind="webhook", name=name, config={"url": f"https://e.x/{name}"}
    )


async def find(repo: Repo, found: Search, *items: int, at: int = NOW, **decision: Any) -> int:
    decisions = [Decision(listing=listing(i), verdict="sent", **decision) for i in items]
    return await repo.listings.record_check(found, decisions, at=at, window_from_ms=None)


async def outbox(repo: Repo) -> list[dict[str, Any]]:
    rows = await repo.db.fetch_all(
        "SELECT id, kind, dedup_key, destination_id, status, attempts FROM outbox ORDER BY id"
    )
    return [dict(row) for row in rows]


# --- Searches ------------------------------------------------------------------------


async def test_the_same_search_twice_is_refused_naming_the_first(repo: Repo) -> None:
    first = await search(repo)

    with pytest.raises(DuplicateSearchError) as refused:
        await repo.searches.add(draft(name="Again"))

    assert refused.value.existing.id == first.id


async def test_two_adds_at_once_cannot_both_get_through(repo: Repo) -> None:
    results = await asyncio.gather(
        repo.searches.add(draft()), repo.searches.add(draft()), return_exceptions=True
    )

    assert sorted(type(r).__name__ for r in results) == ["DuplicateSearchError", "int"]


async def test_a_duplicate_is_a_paused_copy_with_the_same_routes(repo: Repo) -> None:
    hook = await destination(repo)
    original = await search(repo)
    await repo.destinations.set_routes("search", original.id, [hook], route_all=False)

    copy_id = await repo.searches.duplicate(original.id, name="Copy")

    assert copy_id is not None
    copy = await repo.searches.get(copy_id)
    assert copy is not None
    assert (copy.paused, copy.name, copy.route_all) == (True, "Copy", False)
    assert await repo.destinations.chosen("search", copy_id) == [hook]


async def test_changing_what_a_search_asks_starts_it_afresh(repo: Repo) -> None:
    found = await search(repo)
    await find(repo, found, 1)

    await repo.searches.update(found.id, draft("racefiets"))

    assert (await repo.searches.state(found.id)).last_success_at is None


async def test_editing_only_filters_keeps_what_it_has_seen(repo: Repo) -> None:
    found = await search(repo)
    await find(repo, found, 1)

    await repo.searches.update(found.id, draft(interval_s=30))

    assert (await repo.searches.state(found.id)).last_success_at == NOW


# --- Routing -------------------------------------------------------------------------


async def test_a_new_search_goes_to_every_destination_including_later_ones(repo: Repo) -> None:
    found = await search(repo)
    first = await destination(repo, "a")
    later = await destination(repo, "b")

    assert await repo.destinations.routed("search", found.id) == [first, later]


async def test_choosing_no_destinations_means_none(repo: Repo) -> None:
    """An empty list used to mean "everywhere", which is the opposite of what was chosen."""
    await destination(repo)
    found = await search(repo)
    await repo.destinations.set_routes("search", found.id, [], route_all=False)

    assert await find(repo, found, 1) == 0
    assert await outbox(repo) == []


async def test_a_listing_is_announced_once_per_destination(repo: Repo) -> None:
    await destination(repo)
    one = await search(repo)
    two = await search(repo, "gazelle")

    await find(repo, one, 1)
    await find(repo, two, 1)

    assert len(await outbox(repo)) == 1


# --- The outbox ----------------------------------------------------------------------


async def test_a_lease_that_ran_out_is_claimed_again(repo: Repo) -> None:
    """A worker that died mid-send left rows 'sending' forever in vinted-bot."""
    hook = await destination(repo)
    found = await search(repo)
    await find(repo, found, 1)
    [first] = await repo.outbox.claim(hook, 10, lease_s=60, at=NOW)

    assert await repo.outbox.claim(hook, 10, at=NOW + 30) == []
    [again] = await repo.outbox.claim(hook, 10, at=NOW + 61)

    assert again.outbox_id == first.outbox_id


async def test_a_permanent_failure_is_not_retried(repo: Repo) -> None:
    hook = await destination(repo)
    found = await search(repo)
    await find(repo, found, 1)
    [claimed] = await repo.outbox.claim(hook, 10, at=NOW)

    await repo.outbox.mark_failed([claimed.outbox_id], error="410 Gone")

    assert await repo.outbox.claim(hook, 10, at=NOW + 10_000) == []


async def test_stale_alerts_expire_whether_waiting_or_stuck(repo: Repo) -> None:
    hook = await destination(repo)
    found = await search(repo)
    await find(repo, found, 1, 2)
    await repo.outbox.claim(hook, 1, at=NOW)

    expired = await repo.outbox.expire_stale(60, at=NOW + 2 * 3600)

    assert expired == 2


async def test_deactivating_a_destination_cancels_what_waits_for_it(repo: Repo) -> None:
    hook = await destination(repo)
    found = await search(repo)
    await find(repo, found, 1)

    await repo.destinations.deactivate(hook, reason="gone")

    assert [row["status"] for row in await outbox(repo)] == ["cancelled"]


async def test_old_outbox_history_is_pruned(repo: Repo) -> None:
    hook = await destination(repo)
    found = await search(repo)
    await find(repo, found, 1)
    [claimed] = await repo.outbox.claim(hook, 10)
    await repo.outbox.mark_sent([claimed.outbox_id])

    pruned = await repo.housekeeping.prune(retention_days=30, at=NOW + 400 * 86_400)

    assert pruned.outbox == 1


# --- AI verdicts -----------------------------------------------------------------------


async def test_a_verdict_for_a_sent_alert_becomes_an_update_of_it(repo: Repo) -> None:
    hook = await destination(repo)
    found = await search(repo, ai_wish="Een herenfiets", ai_mode="annotate")
    await find(repo, found, 1, ai_pending=True)
    [claimed] = await repo.outbox.claim(hook, 10)
    await repo.outbox.mark_sent([claimed.outbox_id], refs={claimed.outbox_id: "msg-1"})

    queued = await repo.ai.record(
        found.id,
        "nl:m1",
        wish_hash="h",
        model="m",
        decision="alert",
        verdict={"summary": "ok"},
        cost_usd=0.001,
    )

    assert queued == 1
    [update] = await repo.outbox.claim(hook, 10)
    assert (update.kind, update.reply_ref) == ("ai_update", "msg-1")


async def test_asking_again_without_a_cost_keeps_the_cost_paid(repo: Repo) -> None:
    found = await search(repo, ai_wish="Een herenfiets", ai_mode="annotate")
    await find(repo, found, 1, ai_pending=True)
    for cost in (0.002, None):
        await repo.ai.record(
            found.id, "nl:m1", wish_hash="h", model="m", decision="alert", verdict={},
            cost_usd=cost,
        )  # fmt: skip

    assert await repo.db.fetch_value("SELECT cost_usd FROM ai_verdicts") == 0.002


async def test_an_update_waits_until_its_alert_was_sent(repo: Repo) -> None:
    hook = await destination(repo)
    found = await search(repo, ai_wish="Een herenfiets", ai_mode="annotate")
    await find(repo, found, 1, ai_pending=True)
    await repo.ai.record(
        found.id, "nl:m1", wish_hash="h", model="m", decision="alert", verdict={}, cost_usd=None
    )

    claimed = await repo.outbox.claim(hook, 10)

    assert [row.kind for row in claimed] == ["listing"], "the original first, then the edit"


async def test_in_gate_mode_a_skip_cancels_the_held_alert(repo: Repo) -> None:
    hook = await destination(repo)
    found = await search(repo, ai_wish="Een herenfiets", ai_mode="gate")
    await find(repo, found, 1, ai_pending=True, send_at=NOW + 8)

    await repo.ai.record(
        found.id,
        "nl:m1",
        wish_hash="h",
        model="m",
        decision="skip",
        verdict={},
        cost_usd=None,
        gate=True,
    )

    assert await repo.outbox.claim(hook, 10, at=NOW + 60) == []
    assert [r.reason for r in await repo.feed.rejections(found.id)] == ["ai_skip"]


async def skip(repo: Repo, found: Search) -> None:
    await repo.ai.record(
        found.id, "nl:m1", wish_hash=found.wish_hash or "", model="m", decision="skip",
        verdict={}, cost_usd=None, gate=True,
    )  # fmt: skip


async def test_a_skip_does_not_cancel_an_alert_another_search_wants(repo: Repo) -> None:
    """Both searches send to one destination, so they share one outbox row: the gated
    search queued it first, and its AI saying skip must not cost the other one the alert."""
    hook = await destination(repo)
    gated = await search(repo, "racefiets", ai_wish="Een herenfiets", ai_mode="gate")
    plain = await search(repo, "fiets")
    await find(repo, gated, 1, ai_pending=True, send_at=NOW + 8)
    await find(repo, plain, 1)

    await skip(repo, gated)

    [alert] = await repo.outbox.claim(hook, 10, at=NOW + 60)
    assert alert.search_id == plain.id


async def test_a_shared_alert_is_cancelled_once_every_gated_search_said_skip(
    repo: Repo,
) -> None:
    hook = await destination(repo)
    first = await search(repo, "racefiets", ai_wish="Een herenfiets", ai_mode="gate")
    second = await search(repo, "fiets", ai_wish="Een omafiets", ai_mode="gate")
    await find(repo, first, 1, ai_pending=True, send_at=NOW + 8)
    await find(repo, second, 1, ai_pending=True, send_at=NOW + 8)

    await skip(repo, second)
    await skip(repo, first)

    assert await repo.outbox.claim(hook, 10, at=NOW + 60) == []


async def test_muting_one_search_keeps_an_alert_another_search_wants(repo: Repo) -> None:
    """Both searches send to one destination, so they share one outbox row: muting the
    search that queued it must not cost the other one the alert."""
    hook = await destination(repo)
    muted = await search(repo, "racefiets")
    plain = await search(repo, "fiets")
    await find(repo, muted, 1)
    await find(repo, plain, 1)

    await repo.searches.mute(muted.id, NOW + 10 * 86_400)

    [alert] = await repo.outbox.claim(hook, 10, at=NOW + 60)
    assert alert.search_id == plain.id


async def test_muting_a_search_cancels_what_only_it_wanted(repo: Repo) -> None:
    hook = await destination(repo)
    muted = await search(repo, "racefiets")
    await find(repo, muted, 1)

    await repo.searches.mute(muted.id, NOW + 10 * 86_400)

    assert await repo.outbox.claim(hook, 10, at=NOW + 60) == []


async def test_in_gate_mode_a_failed_verdict_releases_the_alert(repo: Repo) -> None:
    hook = await destination(repo)
    found = await search(repo, ai_wish="Een herenfiets", ai_mode="gate")
    await find(repo, found, 1, ai_pending=True, send_at=NOW + 8)

    await repo.ai.failed(found.id, "nl:m1", gate=True)

    assert len(await repo.outbox.claim(hook, 10)) == 1


# --- Housekeeping ----------------------------------------------------------------------


async def test_pruning_an_empty_database_works(repo: Repo) -> None:
    pruned = await repo.housekeeping.prune(retention_days=30, at=NOW)

    assert pruned.listings == 0


async def test_pruning_keeps_saved_listings_and_numbering_never_goes_back(repo: Repo) -> None:
    found = await search(repo)
    await find(repo, found, 1, 2)
    await repo.feed.set_mark("nl:m1", "saved")
    before = await repo.feed.latest_seq()

    await repo.housekeeping.prune(retention_days=30, at=NOW + 60 * 86_400)
    await find(repo, found, 3, at=NOW + 60 * 86_400)

    assert await repo.feed.get("nl:m1") is not None
    assert await repo.feed.get("nl:m2") is None
    new = await repo.feed.get("nl:m3")
    assert new is not None
    assert new.seq > before


async def test_a_short_retention_keeps_what_a_daily_search_window_still_reaches(
    repo: Repo,
) -> None:
    """A daily search asks for three days back: forgetting a listing it saw two days ago
    would announce it again."""
    found = await search(repo)
    await find(repo, found, 1)

    await repo.housekeeping.prune(retention_days=1, at=NOW + 2 * 86_400)

    assert await repo.listings.seen(found.id, ["nl:m1"]) == {"nl:m1"}


async def test_pruning_forgets_old_ai_spend_but_not_today(repo: Repo) -> None:
    await repo.ai.add_spend(0.01, at=NOW - 30 * 86_400)
    await repo.ai.add_spend(0.02, at=NOW)

    await repo.housekeeping.prune(retention_days=30, at=NOW)

    assert await repo.ai.spent_since(0) == (1, 0.02)


async def test_money_comes_back_as_the_cents_that_went_in(repo: Repo) -> None:
    found = await search(repo)
    await repo.listings.record_check(
        found,
        [Decision(listing=listing(1, price_cents=12_345), verdict="sent")],
        at=NOW,
        window_from_ms=None,
    )

    stored = await repo.feed.get("nl:m1")

    assert stored is not None
    assert stored.listing.price_cents == 12_345
