"""The two request budgets, and stopping everything after a refusal."""

from __future__ import annotations

import asyncio

import pytest

from marktplaats_monitor.engine.pacing import PROBE_EVERY_S, RAMP_S, Pacer


class Time:
    """A clock that only moves when the pacer sleeps (or a test says so)."""

    def __init__(self) -> None:
        self.now = 100.0
        self.slept: list[float] = []

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def pacer(time: Time, search_per_s: float = 4.0, detail_per_s: float = 0.5) -> Pacer:
    return Pacer(search_per_s, detail_per_s, clock=time.clock, sleep=time.sleep)


async def test_searches_are_spaced_evenly_never_in_a_burst() -> None:
    time = Time()
    budget = pacer(time, search_per_s=2.0)

    for _ in range(5):
        await budget.acquire("search")

    assert time.slept == [0.5, 0.5, 0.5, 0.5]


async def test_listing_pages_have_their_own_slower_budget() -> None:
    time = Time()
    budget = pacer(time)

    await budget.acquire("detail")
    await budget.acquire("search")
    await budget.acquire("detail")

    assert time.slept == [2.0], "searches do not wait for listing pages"


async def test_a_refusal_stops_every_request_until_a_probe() -> None:
    time = Time()
    budget = pacer(time)

    assert budget.refused() == PROBE_EVERY_S
    assert budget.blocked_for() == PROBE_EVERY_S
    await budget.acquire("detail")

    assert time.now == 100.0 + PROBE_EVERY_S


async def test_while_probing_only_one_request_goes_out_every_ten_seconds() -> None:
    time = Time()
    budget = pacer(time)
    budget.refused()
    time.now += PROBE_EVERY_S

    await budget.acquire("search")  # the probe
    assert budget.blocked_for() == PROBE_EVERY_S, "the others wait for its answer"

    budget.refused()  # still blocked
    await budget.acquire("search")
    assert time.now == 100.0 + 2 * PROBE_EVERY_S


async def test_after_a_block_it_resumes_at_half_speed_and_ramps_up() -> None:
    time = Time()
    budget = pacer(time, search_per_s=4.0)
    budget.refused()
    time.now += PROBE_EVERY_S
    await budget.acquire("search")
    budget.answered()

    assert budget.speed() == 0.5
    await budget.acquire("search")
    await budget.acquire("search")
    assert time.slept[-1] == pytest.approx(0.5), "two a second instead of four"
    time.now += RAMP_S
    assert budget.speed() == 1.0


async def test_a_longer_retry_after_wins_and_a_shorter_one_does_not() -> None:
    budget = pacer(Time())

    assert budget.refused(retry_after=90) == 90
    assert budget.refused(retry_after=1) == PROBE_EVERY_S


async def test_a_turn_reserved_before_a_refusal_waits_for_the_block() -> None:
    """A search already waiting for its slot must not go out into a fresh block."""
    time = Time()
    budget = pacer(time, search_per_s=1.0)
    await budget.acquire("search")

    async def refuse_meanwhile(seconds: float) -> None:
        time.slept.append(seconds)
        time.now += seconds
        if len(time.slept) == 1:
            budget.refused()

    budget._sleep = refuse_meanwhile
    await budget.acquire("search")

    assert time.now >= 101.0 + PROBE_EVERY_S


async def test_callers_get_their_turns_in_order() -> None:
    budget = Pacer(1000.0)
    order: list[int] = []

    async def ask(n: int) -> None:
        await budget.acquire("search")
        order.append(n)

    await asyncio.gather(*(ask(n) for n in range(5)))

    assert order == [0, 1, 2, 3, 4]


def test_budgets_must_be_positive() -> None:
    with pytest.raises(ValueError, match="positive"):
        Pacer(0)
