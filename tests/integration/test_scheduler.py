"""When searches are checked: shared requests, the request budget, and failures."""

from __future__ import annotations

import asyncio
import random
from typing import Any

import pytest

from marktplaats_monitor.db import Repo
from marktplaats_monitor.engine.pacing import PROBE_EVERY_S, Pacer
from marktplaats_monitor.engine.poller import Poller
from marktplaats_monitor.engine.scheduler import HEADROOM, Group, Scheduler, ladder, stretch
from marktplaats_monitor.marktplaats.errors import (
    ApiChangedError,
    BlockedError,
    InvalidSearchError,
    NetworkError,
)
from marktplaats_monitor.marktplaats.urls import SearchSpec
from marktplaats_monitor.rules import SearchDraft
from tests.fakes import FakeClient, FakeClock, listing


class NoJitter(random.Random):
    """Every random spread at its low end, so times are exact."""

    def uniform(self, a: float, b: float) -> float:
        del b
        return a


class Setup:
    def __init__(self, repo: Repo, *, budget: float = 1.5) -> None:
        self.repo = repo
        self.client = FakeClient()
        self.clock = FakeClock()
        self.pacer = Pacer(1000.0, clock=self.clock)
        poller = Poller(
            repo=repo,
            client=self.client,
            pacer=self.pacer,
            default_timezone="UTC",
            clock=self.clock,
        )
        self.scheduler = Scheduler(
            repo=repo,
            poller=poller,
            pacer=self.pacer,
            requests_per_s=budget,
            clock=self.clock,
            rng=NoJitter(),
        )

    async def add(self, query: str = "fiets", **fields: Any) -> int:
        draft = SearchDraft(
            name=fields.pop("name", query),
            source_url=f"https://www.marktplaats.nl/q/{query}/",
            spec=SearchSpec(site=fields.pop("site", "nl"), query=query),
            **fields,
        )
        return await self.repo.searches.add(draft)

    def group(self, query: str = "fiets") -> Group:
        return next(g for g in self.scheduler.groups.values() if g.searches[0].spec.query == query)


@pytest.fixture
def setup(repo: Repo) -> Setup:
    return Setup(repo)


def test_the_budget_stretches_intervals_only_when_it_must() -> None:
    assert stretch([5, 5, 5], 1.5) == 0
    assert stretch([5] * 12, 1.5) == pytest.approx(8)


def test_only_the_most_frequent_searches_are_slowed() -> None:
    """Two every 2 s and one hourly at half a request a second: the hourly one keeps its
    hour, and the fast pair share what is left."""
    floor = stretch([2, 2, 3600], 0.5)

    assert floor == pytest.approx(2 / (0.5 - 1 / 3600))
    assert floor < 3600


def test_failures_back_off_on_a_doubling_ladder() -> None:
    assert [ladder(n, 15, 600) for n in range(1, 8)] == [15, 30, 60, 120, 240, 480, 600]


async def test_identical_searches_are_fetched_with_one_request(setup: Setup) -> None:
    first = await setup.add(interval_s=10)
    second = await setup.repo.searches.duplicate(first, name="Copy")
    assert second is not None
    await setup.repo.searches.set_paused(second, False)
    await setup.add("racefiets")

    await setup.scheduler.reload()
    group = setup.group()
    await setup.scheduler.check(group)

    assert len(setup.scheduler.groups) == 2
    assert sorted(group.ids) == sorted([first, second])
    assert len(setup.client.searches) == 1


async def test_a_shared_request_runs_at_its_most_eager_members_interval(setup: Setup) -> None:
    first = await setup.add(interval_s=60)
    second = await setup.repo.searches.duplicate(first)
    assert second is not None
    await setup.repo.searches.set_paused(second, False)
    copy = await setup.repo.searches.get(second)
    assert copy is not None
    draft = copy.draft()
    await setup.repo.searches.update(second, draft.model_copy(update={"interval_s": 7}))

    await setup.scheduler.reload()

    assert setup.group().effective_s == 7


async def test_more_searches_than_the_budget_carries_are_checked_less_often(
    setup: Setup,
) -> None:
    ids = [await setup.add(f"zoek{n}", interval_s=5) for n in range(11)]
    ids.append(await setup.add("in belgie", site="be-nl", interval_s=5))

    await setup.scheduler.reload()

    expected = round(12 / (1.5 * HEADROOM), 1)
    intervals = setup.scheduler.effective_intervals()
    assert set(intervals.values()) == {expected}, "one budget for all three sites"
    states = await setup.repo.searches.states()
    assert states[ids[0]].effective_interval_s == expected


async def test_a_refusal_backs_everything_off(setup: Setup) -> None:
    search_id = await setup.add()
    await setup.scheduler.reload()
    setup.client.errors.append(BlockedError("403"))

    wait = await setup.scheduler.check(setup.group())

    assert wait == PROBE_EVERY_S
    state = await setup.repo.searches.state(search_id)
    assert (state.last_error_kind, state.backoff_until) == (
        "blocked",
        int(setup.clock.now + PROBE_EVERY_S),
    )
    assert setup.pacer.blocked_for() == PROBE_EVERY_S


async def test_searches_due_during_a_cooldown_wait_without_asking(setup: Setup) -> None:
    await setup.add()
    await setup.add("racefiets")
    await setup.scheduler.reload()
    setup.pacer.refused()
    setup.clock.advance(5)

    due = setup.scheduler._take_due(setup.clock.now)

    assert due == []
    assert setup.client.searches == []


async def test_a_search_marktplaats_refuses_is_paused_with_the_reason(setup: Setup) -> None:
    search_id = await setup.add()
    await setup.scheduler.reload()
    setup.client.errors.append(
        InvalidSearchError("Marktplaats does not know this category.", reason="unknown_category")
    )

    await setup.scheduler.check(setup.group())

    search = await setup.repo.searches.get(search_id)
    assert search is not None
    assert (search.paused, search.paused_reason) == (
        True,
        "Marktplaats does not know this category.",
    )
    assert setup.scheduler.groups == {}
    await setup.scheduler.reload()
    assert setup.scheduler.groups == {}, "and it is not retried every few seconds"


async def test_a_changed_api_waits_longer_each_time(setup: Setup) -> None:
    await setup.add()
    await setup.scheduler.reload()
    group = setup.group()
    setup.client.errors.extend([ApiChangedError("moved"), ApiChangedError("moved")])

    assert [await setup.scheduler.check(group) for _ in range(2)] == [15, 30]


async def test_a_network_failure_retries_soon_then_less_often(setup: Setup) -> None:
    search_id = await setup.add(interval_s=2)
    await setup.scheduler.reload()
    group = setup.group()
    setup.client.errors.extend([NetworkError("down")] * 3)

    waits = [await setup.scheduler.check(group) for _ in range(3)]

    assert waits == [5, 10, 20]
    assert (await setup.repo.searches.state(search_id)).consecutive_failures == 3


async def test_a_good_check_resets_the_ladder(setup: Setup) -> None:
    await setup.add(interval_s=2)
    await setup.scheduler.reload()
    group = setup.group()
    setup.client.errors.append(NetworkError("down"))
    await setup.scheduler.check(group)

    await setup.scheduler.check(group)

    assert group.failures == 0


async def test_a_backoff_survives_a_restart(setup: Setup, repo: Repo) -> None:
    search_id = await setup.add()
    until = int(setup.clock.now) + 300
    await repo.searches.record_failure(
        search_id, kind="blocked", error="403", backoff_until=until, at=int(setup.clock.now)
    )

    await setup.scheduler.reload()

    assert setup.scheduler._next_due() == until


async def test_the_scheduler_runs_checks_until_stopped(repo: Repo) -> None:
    """The loop itself, on the real event loop: due searches are checked, then it stops."""
    client = FakeClient()
    client.add(listing(1))
    pacer = Pacer(1000.0)
    poller = Poller(repo=repo, client=client, pacer=pacer, default_timezone="UTC")
    scheduler = Scheduler(
        repo=repo, poller=poller, pacer=pacer, requests_per_s=1000.0, rng=NoJitter()
    )
    await repo.searches.add(
        SearchDraft(name="x", source_url="u", spec=SearchSpec(query="fiets"), interval_s=2)
    )
    stop = asyncio.Event()

    task = asyncio.create_task(scheduler.run(stop))
    for _ in range(100):
        await asyncio.sleep(0.01)
        if client.searches:
            break
    stop.set()
    await asyncio.wait_for(task, timeout=2)

    assert len(client.searches) == 1
