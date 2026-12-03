"""What every notification channel has to provide, and what a send can come back with."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from marktplaats_monitor.deals import TIERS, Tier

if TYPE_CHECKING:
    from marktplaats_monitor.deliver.render import Alert


@dataclass(frozen=True, slots=True)
class SendResult:
    """How a send went, in the terms the dispatcher needs to act on.

    Every outbox id of a batch ends up in at most one of `delivered`, `retry` and `held`.
    One that is in none was refused outright (the platform rejected that message and
    sending it again would be refused again): the dispatcher marks it failed.
    """

    delivered: list[int] = field(default_factory=list)
    retry: list[int] = field(default_factory=list)
    # Back in the queue without counting as a try: never sent because something before
    # them in the batch stopped it, or turned away only because the server asked us to
    # wait (a 429). Counting those gave up on alerts nothing was wrong with; the outbox's
    # expiry still bounds how long they wait.
    held: list[int] = field(default_factory=list)
    retry_after_s: float | None = None
    # The destination itself is finished (deleted webhook, blocked bot): switch it off.
    permanent_error: str | None = None
    error: str | None = None
    # A platform-wide pause (Discord's global rate limit), for every destination of the kind.
    pause_all_for_s: float | None = None
    # The destination's server refused more until then (unix seconds): stop sending to it
    # until that moment, with `error` as the reason shown on the Alerts page.
    pause_until: int | None = None
    # The platform's id of the message each delivered outbox row went out in, so a later
    # AI verdict or "sold" can edit it. Stored as the outbox row's `sent_ref`.
    refs: dict[int, str] = field(default_factory=dict)
    # Why it failed, as an i18n key (`alert.problem.*`) a person can act on; `error` keeps
    # the platform's own words for the log.
    problem: str | None = None

    @property
    def failure(self) -> str | None:
        """Why nothing arrived, or None when it did."""
        return self.permanent_error or self.error


class Sender(Protocol):
    """One notification channel."""

    kind: str

    @property
    def max_batch(self) -> int:
        """How many alerts this channel can take in one go."""
        ...

    async def send(self, alerts: list[Alert]) -> SendResult:
        """Deliver alerts in order. One with `edit_ref` set edits that message instead."""
        ...

    async def send_status(self, message: str) -> SendResult:
        """Deliver a notice about the app itself: a warning, a recovery, a new version."""
        ...

    async def aclose(self) -> None: ...


class SenderConfigError(ValueError):
    """A destination is missing something it needs, such as a webhook URL."""


def require(config: dict[str, Any], key: str, kind: str) -> str:
    value = config.get(key)
    if not isinstance(value, str) or not value.strip():
        raise SenderConfigError(f"{kind} destination needs a {key!r}")
    return value.strip()


def parse_tiers(config: dict[str, Any], key: str, default: tuple[Tier, ...]) -> frozenset[Tier]:
    """A destination's list of deal tiers ("steal", "deal", "normal") under `key`."""
    raw = config.get(key)
    if raw is None:
        return frozenset(default)
    if isinstance(raw, str):
        raw = [part.strip() for part in raw.split(",") if part.strip()]
    if not isinstance(raw, list):
        raise SenderConfigError(f"{key} must be a list of tiers: steal, deal, normal")
    tiers: set[Tier] = set()
    for value in raw:
        tier = next((known for known in TIERS if known == str(value).strip().lower()), None)
        if tier is None:
            raise SenderConfigError(f"{key} can only hold steal, deal and normal, not {value!r}")
        tiers.add(tier)
    return frozenset(tiers)
