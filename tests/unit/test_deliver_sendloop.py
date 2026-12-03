"""The one send loop: what each kind of failure means for every alert in a batch."""

from __future__ import annotations

from marktplaats_monitor.deliver.base import SendResult
from marktplaats_monitor.deliver.ratelimit import RateLimits
from marktplaats_monitor.deliver.sendloop import Message, Outcome, combine, send_all


def batch() -> list[Message]:
    return [Message({}, (1,)), Message({}, (2, 3)), Message({}, (4,))]


def scripted(*outcomes: Outcome):  # type: ignore[no-untyped-def]
    replies = list(outcomes)
    posted: list[tuple[int, ...]] = []

    async def post(message: Message) -> Outcome:
        posted.append(message.outbox_ids)
        return replies.pop(0)

    return post, posted


async def test_everything_sent_carries_each_rows_message_ref() -> None:
    post, _ = scripted(Outcome.sent("a"), Outcome.sent("b"), Outcome.sent(None))
    result = await send_all(batch(), post)
    assert (result.delivered, result.refs) == ([1, 2, 3, 4], {1: "a", 2: "b", 3: "b"})


async def test_a_transient_failure_retries_that_message_and_holds_the_rest() -> None:
    post, posted = scripted(Outcome.sent("a"), Outcome.transient("timeout"))
    result = await send_all(batch(), post)
    assert posted == [(1,), (2, 3)]
    assert (result.delivered, result.retry, result.held, result.problem) == (
        [1],
        [2, 3],
        [4],
        "alert.problem.unreachable",
    )


async def test_being_told_to_slow_down_costs_no_try() -> None:
    post, _ = scripted(Outcome.slow_down("429", 3.0, pause_all_for_s=3.0))
    result = await send_all(batch(), post)
    assert (result.retry, result.held, result.retry_after_s, result.pause_all_for_s) == (
        [],
        [1, 2, 3, 4],
        3.0,
        3.0,
    )


async def test_a_refused_message_is_dropped_and_the_rest_kept() -> None:
    post, _ = scripted(Outcome.sent("a"), Outcome.refused("400 bad photo"))
    result = await send_all(batch(), post)
    assert (result.delivered, result.retry, result.held, result.permanent_error) == (
        [1],
        [],
        [4],
        None,
    )


async def test_a_gone_destination_stops_everything_and_says_why() -> None:
    post, _ = scripted(Outcome.gone("403 blocked", "alert.problem.telegram_blocked"))
    result = await send_all(batch(), post)
    assert (result.held, result.permanent_error, result.problem) == (
        [],
        "403 blocked",
        "alert.problem.telegram_blocked",
    )


async def test_a_server_pause_holds_everything_until_then() -> None:
    post, _ = scripted(Outcome.paused("quota", "alert.problem.ntfy_daily_limit", 1_800_000_000))
    result = await send_all(batch(), post)
    assert (result.held, result.pause_until) == ([1, 2, 3, 4], 1_800_000_000)


def test_a_fallback_send_finishes_what_the_first_left() -> None:
    first = SendResult(delivered=[1], refs={1: "a"}, retry=[2], error="x")
    second = SendResult(delivered=[2], refs={2: "b"})
    merged = combine(first, second)
    assert (merged.delivered, merged.retry, merged.refs, merged.error) == (
        [1, 2],
        [],
        {1: "a", 2: "b"},
        None,
    )


def test_destinations_on_one_chat_share_one_bucket() -> None:
    limits = RateLimits()
    first = limits.bucket("telegram:chat:-100", 20 / 60)
    second = limits.bucket("telegram:chat:-100", 1.0)
    assert first is second
    assert limits.bucket("telegram:chat:-200", 20 / 60) is not first
    assert limits.gate("discord") is limits.gate("discord")


async def test_a_shared_bucket_spaces_two_destinations_together() -> None:
    now = [0.0]
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)
        now[0] += seconds

    limits = RateLimits(clock=lambda: now[0], sleep=sleep)
    for _ in range(3):
        await limits.bucket("discord:webhook:1", 2.0, 1.0).acquire()
    assert slept == [0.5, 0.5]
