"""The rows the rest of the app reads and writes, as plain Python objects.

Nothing here touches the database; the per-domain modules next to this one turn rows into
these and back. Money is integer cents throughout.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from marktplaats_monitor.deals import deal_percent
from marktplaats_monitor.marktplaats.models import Listing, ListingDetail, PriceType, SiteKey
from marktplaats_monitor.rules import SearchDraft

Market = Literal["nl", "be"]
Verdict = Literal["seeded", "sent", "skipped", "quiet", "summarized"]
AiState = Literal["pending", "done", "failed"]
Mark = Literal["saved", "hidden", "seen"]
MarkFilter = Literal["visible", "saved", "hidden", "unseen", "all"]
WatchKind = Literal["listing", "seller"]
WatchStatus = Literal["active", "reserved", "gone"]
DestinationKind = Literal["telegram", "discord", "ntfy", "webhook", "apprise", "rss"]
DESTINATION_KINDS: tuple[DestinationKind, ...] = (
    "telegram",
    "discord",
    "ntfy",
    "webhook",
    "apprise",
    "rss",
)

# What an outbox row asks a destination to say.
#   listing        a search found something
#   ai_update      the AI verdict for an alert already sent: edit it, or reply to it
#   price_drop     a watched listing got cheaper (payload: previous_price_cents, drop_pct)
#   reserved       a watched listing was reserved
#   unreserved     ... and is available again
#   gone           a watched listing was sold or removed
#   seller_upload  a followed seller placed something new
#   summary        what matched during quiet hours, or (payload reason "catch_up") what a
#                  check after a long gap recorded without announcing (payload: search_id,
#                  count, keys)
OutboxKind = Literal[
    "listing",
    "ai_update",
    "price_drop",
    "reserved",
    "unreserved",
    "gone",
    "seller_upload",
    "summary",
]
WATCH_EVENT_KINDS: frozenset[OutboxKind] = frozenset(
    {"price_drop", "reserved", "unreserved", "gone", "seller_upload"}
)


def market_of(site: SiteKey) -> Market:
    """2dehands and 2ememain are one Belgian index: ids and sellers are shared across them."""
    return "nl" if site == "nl" else "be"


class Search(SearchDraft):
    """A stored search: what someone chose (`SearchDraft`) and what the app keeps about it."""

    id: int
    paused: bool = False
    # Set when the app paused it by itself because Marktplaats refused the search.
    paused_reason: str | None = None
    # True: every active destination, including ones added later. False: the chosen ones.
    route_all: bool = True
    muted_until: int | None = None
    created_at: int = 0
    updated_at: int = 0

    @property
    def site(self) -> SiteKey:
        return self.spec.site

    def is_muted(self, now: int) -> bool:
        return self.muted_until is not None and now < self.muted_until

    def draft(self) -> SearchDraft:
        """Just what someone chose, for an edit."""
        return SearchDraft.model_validate(self.model_dump(include=set(SearchDraft.model_fields)))


@dataclass(frozen=True, slots=True)
class SearchState:
    """What happened the last few times a search was checked."""

    search_id: int
    last_check_at: int | None = None
    last_success_at: int | None = None
    last_error: str | None = None
    last_error_kind: str | None = None
    consecutive_failures: int = 0
    backoff_until: int | None = None
    last_window_from_ms: int | None = None
    last_new_at: int | None = None
    checks_total: int = 0
    listings_seen_total: int = 0
    blocks: int = 0
    rate_limits: int = 0
    effective_interval_s: float | None = None

    @property
    def is_first_run(self) -> bool:
        """True until a check has completed, which is what keeps the first one silent."""
        return self.last_success_at is None


@dataclass(frozen=True, slots=True)
class Decision:
    """What a check decided about one listing it had not seen before."""

    listing: Listing
    verdict: Verdict
    # A judge.Reason code and its values, for skipped listings.
    reason: str | None = None
    params: Mapping[str, Any] = field(default_factory=dict)
    # The listing's own page, when something needed it; its dates are kept with the listing.
    detail: ListingDetail | None = None
    typical_price_cents: int | None = None
    # Not before then: the end of quiet hours (hold), or the AI's few seconds (gate).
    send_at: int | None = None
    # Counted from the end of quiet hours rather than from now, for expiry.
    held_until: int | None = None
    silent: bool = False
    # An AI verdict has been asked for.
    ai_pending: bool = False


@dataclass(frozen=True, slots=True)
class Destination:
    """Somewhere alerts go."""

    id: int
    kind: str
    name: str
    config: dict[str, Any]
    active: bool = True
    notify_status: bool = False
    failure_count: int = 0
    deactivated_reason: str | None = None
    paused_until: int | None = None
    paused_reason: str | None = None
    last_success_at: int | None = None

    def is_paused(self, now: int) -> bool:
        return self.paused_until is not None and now < self.paused_until


@dataclass(frozen=True, slots=True)
class PendingNotification:
    """One claimed outbox row, joined with everything it needs to render."""

    outbox_id: int
    destination_id: int
    kind: OutboxKind
    attempts: int
    # None only for a summary.
    listing: Listing | None
    search_id: int | None = None
    # The search's name, or the watch's label.
    source_name: str = ""
    search_color: str | None = None
    watch_id: int | None = None
    # When the listing was first seen: the honest "found it" moment, even if delivery
    # retries push the message out later.
    detected_at: int | None = None
    # When the seller placed it, if its page was read.
    posted_at: int | None = None
    typical_price_cents: int | None = None
    # From this search's postcode.
    distance_m: int | None = None
    silent: bool = False
    payload: Mapping[str, Any] = field(default_factory=dict)
    # For an ai_update: the destination's id of the message to edit.
    reply_ref: str | None = None
    ai_state: AiState | None = None
    # The AI verdict as the AI workstream's model dumped it, once there is one.
    ai_verdict: Mapping[str, Any] | None = None
    bid_count: int | None = None
    highest_bid_cents: int | None = None
    # When the seller's account was opened, if the listing's page was read.
    seller_since: int | None = None

    @property
    def deal_pct(self) -> int | None:
        """Percent under the search's typical price. None without enough history."""
        if self.listing is None:
            return None
        return deal_percent(self.listing.price_cents, self.typical_price_cents)


@dataclass(frozen=True, slots=True)
class StatusNotice:
    """A status notice waiting for one destination to accept it."""

    id: int
    destination_id: int
    message: str
    attempts: int
    created_at: int


@dataclass(frozen=True, slots=True)
class RejectionRecord:
    """One row of "not sent, and why"."""

    id: int
    search_id: int
    dedup_key: str
    reason: str
    params: dict[str, Any]
    title: str | None
    price_cents: int | None
    price_type: PriceType | None
    photo_url: str | None
    url: str | None
    created_at: int


@dataclass(frozen=True, slots=True)
class FeedItem:
    """A listing as the dashboard shows it: the listing, where it came from, its marks."""

    seq: int
    listing: Listing
    first_seen_at: int
    search_id: int | None
    search_name: str | None
    search_color: str | None
    watch_id: int | None
    typical_price_cents: int | None
    distance_m: int | None
    marks: frozenset[Mark]
    ai_decision: str | None = None

    @property
    def deal_pct(self) -> int | None:
        return deal_percent(self.listing.price_cents, self.typical_price_cents)


@dataclass(frozen=True, slots=True)
class BlockedSeller:
    market: Market
    seller_id: int
    name: str | None
    reason: str | None
    created_at: int


@dataclass(frozen=True, slots=True)
class Watch:
    """A listing watched for price drops, reservations and its sale, or a followed seller."""

    id: int
    kind: WatchKind
    site: SiteKey
    target_id: str
    label: str
    last_price_cents: int | None
    last_price_type: str | None
    last_status: str | None
    last_checked_at: int | None
    next_check_at: int
    last_error: str | None
    active: bool
    route_all: bool
    created_at: int

    @property
    def is_first_check(self) -> bool:
        return self.last_checked_at is None


@dataclass(frozen=True, slots=True)
class AiVerdictRecord:
    id: int
    dedup_key: str
    wish_hash: str
    model: str
    decision: str
    verdict: dict[str, Any]
    cost_usd: float | None
    created_at: int


@dataclass(frozen=True, slots=True)
class SupportState:
    """Where the dashboard's request for support stands. web/support.py decides from it."""

    times_shown: int
    last_shown_at: int
    opted_out: bool
    # When an alert last reached someone, or None if none ever has.
    last_alert_at: int | None


@dataclass(frozen=True, slots=True)
class DailyFinds:
    day: str
    search_id: int
    count: int


@dataclass(frozen=True, slots=True)
class HeatCell:
    # Monday is 0, as in Python's datetime.
    weekday: int
    hour: int
    count: int


@dataclass(frozen=True, slots=True)
class DailyMedian:
    day: str
    search_id: int
    median_cents: int


@dataclass(frozen=True, slots=True)
class Activity:
    """Everything the stats page charts, from one pass over recent finds."""

    daily_finds: list[DailyFinds]
    heatmap: list[HeatCell]
    daily_medians: list[DailyMedian]
    # How long after the seller placed it a listing reached us, where its page said.
    latency_p50_s: int | None
    latency_p90_s: int | None
    latency_samples: int


@dataclass(frozen=True, slots=True)
class DeliveryCounts:
    destination_id: int
    name: str
    kind: str
    sent: int
    failed: int
    pending: int


@dataclass(frozen=True, slots=True)
class Totals:
    searches: int
    active_searches: int
    listings_found: int
    found_today: int
    notifications_sent: int
    notifications_pending: int
    watches: int
    blocked_sellers: int


@dataclass(frozen=True, slots=True)
class DailyChecks:
    day: str
    search_id: int
    checks: int
    failures: int
    new_listings: int
    matches: int
