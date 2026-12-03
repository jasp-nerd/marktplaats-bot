"""The one loop every sender uses: post messages in order, stop at the first problem.

In vinted-bot each of the five senders had its own copy of this loop, and the copies
drifted: Discord's fallback dropped the pause-until time, Apprise put alerts that were never
attempted in `retry` (costing them a try), the webhook retried a 400 six times. Here a sender
only turns alerts into `Message`s and says what one post came back as (an `Outcome`); this
module alone decides what that means for every alert in the batch.

The rules:

- Stop at the first failure. Later messages stay queued in order and are sent nothing twice.
- What was never attempted is *held*: back in the queue without spending a try.
- A transient failure (network, a 5xx) puts that message's alerts in *retry*.
- A request to slow down (429) holds that message too: nothing is wrong with it.
- A refusal (400: the platform will never accept this payload) drops that message's alerts
  and holds the rest, which may well be fine.
- A dead destination (deleted webhook, blocked bot) stops everything and says so.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from marktplaats_monitor.deliver.base import SendResult

OutcomeKind = Literal["sent", "transient", "slow_down", "refused", "gone", "paused"]


@dataclass(frozen=True, slots=True)
class Message:
    """One request's worth of alerts: the body to post and the outbox rows it carries."""

    payload: dict[str, Any]
    outbox_ids: tuple[int, ...]
    # Sender-specific details for the post (a Telegram method, an edit target).
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Outcome:
    """What one post came back as. Build these with the constructors below."""

    kind: OutcomeKind
    # The platform's message id, for a later edit ("sent" only).
    ref: str | None = None
    error: str | None = None
    # An i18n key (`alert.problem.*`) that tells a person what to do about it.
    problem: str | None = None
    retry_after_s: float | None = None
    pause_all_for_s: float | None = None
    pause_until: int | None = None

    @classmethod
    def sent(cls, ref: str | None = None) -> Outcome:
        return cls("sent", ref=ref)

    @classmethod
    def transient(
        cls,
        error: str,
        problem: str = "alert.problem.unreachable",
        retry_after_s: float | None = None,
    ) -> Outcome:
        return cls("transient", error=error, problem=problem, retry_after_s=retry_after_s)

    @classmethod
    def slow_down(
        cls,
        error: str,
        retry_after_s: float,
        *,
        problem: str = "alert.problem.rate_limited",
        pause_all_for_s: float | None = None,
    ) -> Outcome:
        return cls(
            "slow_down",
            error=error,
            problem=problem,
            retry_after_s=retry_after_s,
            pause_all_for_s=pause_all_for_s,
        )

    @classmethod
    def refused(cls, error: str, problem: str = "alert.problem.refused") -> Outcome:
        return cls("refused", error=error, problem=problem)

    @classmethod
    def gone(cls, error: str, problem: str) -> Outcome:
        """The destination is finished: retrying spends allowance for nothing."""
        return cls("gone", error=error, problem=problem)

    @classmethod
    def paused(cls, error: str, problem: str, until: int) -> Outcome:
        """The server refuses more until `until` (unix seconds), such as a daily quota."""
        return cls("paused", error=error, problem=problem, pause_until=until)


Post = Callable[[Message], Awaitable[Outcome]]


async def send_all(messages: Sequence[Message], post: Post) -> SendResult:
    """Post `messages` in order and turn what happened into one `SendResult`."""
    delivered: list[int] = []
    refs: dict[int, str] = {}
    for index, message in enumerate(messages):
        outcome = await post(message)
        if outcome.kind == "sent":
            delivered.extend(message.outbox_ids)
            if outcome.ref is not None:
                refs.update(dict.fromkeys(message.outbox_ids, outcome.ref))
            continue
        untried = [i for later in messages[index + 1 :] for i in later.outbox_ids]
        return _stopped(outcome, list(message.outbox_ids), untried, delivered, refs)
    return SendResult(delivered=delivered, refs=refs)


def _stopped(
    outcome: Outcome,
    current: list[int],
    untried: list[int],
    delivered: list[int],
    refs: dict[int, str],
) -> SendResult:
    common: dict[str, Any] = {
        "delivered": delivered,
        "refs": refs,
        "error": outcome.error,
        "problem": outcome.problem,
        "retry_after_s": outcome.retry_after_s,
    }
    match outcome.kind:
        case "transient":
            return SendResult(retry=current, held=untried, **common)
        case "slow_down":
            return SendResult(
                held=[*current, *untried], pause_all_for_s=outcome.pause_all_for_s, **common
            )
        case "refused":
            return SendResult(held=untried, **common)
        case "paused":
            return SendResult(held=[*current, *untried], pause_until=outcome.pause_until, **common)
        case _:  # gone
            return SendResult(permanent_error=outcome.error, **common)


def combine(first: SendResult, second: SendResult) -> SendResult:
    """A send that was finished by a second `send_all`, such as a fallback layout.

    `second` covers alerts `first` did not deliver, so its verdict on those stands.
    """
    return SendResult(
        delivered=[*first.delivered, *second.delivered],
        retry=second.retry,
        held=second.held,
        retry_after_s=second.retry_after_s,
        permanent_error=second.permanent_error,
        error=second.error,
        pause_all_for_s=second.pause_all_for_s,
        pause_until=second.pause_until,
        refs={**first.refs, **second.refs},
        problem=second.problem,
    )
