"""One alert, worked out once, before any channel lays it out.

Every sender used to make its own decisions about which price leads, how a distance reads
and which links exist, and they drifted apart. Now the decisions live here, every word goes
through `t()`, and the channel modules only arrange the result: a Telegram caption, a
Discord card and an ntfy push always agree, in Dutch, English or French.

Nothing here does I/O, which is also what lets the dashboard preview an alert without
sending one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final, Literal

from marktplaats_monitor.ai.judge import Verdict
from marktplaats_monitor.deals import Tier, tier_for
from marktplaats_monitor.i18n import Language, t
from marktplaats_monitor.marktplaats import urls
from marktplaats_monitor.marktplaats.models import Listing, ListingDetail, PriceType, SiteKey

APP_NAME = "marktplaats-monitor"
ICON_URL = (
    "https://raw.githubusercontent.com/jasp-nerd/marktplaats-monitor/main/docs/media/icon-256.png"
)

# Accent colours from the palette: action blue for a search without a colour of its own,
# the orange highlighter for a deal, ink for anything no longer for sale or about the app.
BRAND_COLOUR: Final = 0x116DB4
DEAL_COLOUR: Final = 0xEDA566
INK_COLOUR: Final = 0x2D3C4D

SITE_NAMES: Final[dict[SiteKey, str]] = {
    "nl": "Marktplaats",
    "be-nl": "2dehands",
    "be-fr": "2ememain",
}

# What an alert is about. `ai_update` re-renders an alert already sent, with its verdict.
AlertKind = Literal[
    "listing", "price_drop", "reserved", "unreserved", "gone", "seller_upload", "ai_update"
]
# Kinds that say a listing is (for now) not for sale: no action buttons on those.
UNAVAILABLE_KINDS: Final = frozenset({"reserved", "gone"})

# Bundling a round of finds: `single` is one message per listing, `round` one message for
# everything a check found, `auto` single until a burst makes that unreadable.
Bundling = Literal["auto", "single", "round"]
BUNDLINGS: Final[tuple[Bundling, ...]] = ("auto", "single", "round")

# Long titles are cut here everywhere: past this it is keyword stuffing that pushes the
# price off a phone screen.
MAX_TITLE = 120
MAX_SEARCH_NAME = 60
MAX_FACT = 80
MAX_AI_TEXT = 300
MAX_RED_FLAGS = 3
# A "found N s after it was placed" line only means something for a fresh find; one found
# an hour later is a catch-up after a gap, and saying so would read as slow.
MAX_SPEED_S = 3600
# Under a month old is "new account": the classic scam pattern with a bargain price.
NEW_ACCOUNT_DAYS = 30


@dataclass(frozen=True, slots=True)
class Alert:
    """What one alert is about: everything rendering needs, and nothing from the database.

    The dispatcher builds these from outbox rows; the preview builds one from a sample.
    Times are unix seconds, money integer cents.
    """

    outbox_id: int
    listing: Listing
    kind: AlertKind = "listing"
    language: Language = "nl"
    detail: ListingDetail | None = None
    verdict: Verdict | None = None
    # A verdict is on its way and will be edited in: the alert says so.
    ai_pending: bool = False
    # AI is set up and this listing has no verdict: offer the "AI-oordeel" button.
    ai_offered: bool = False
    search_id: int | None = None
    # The search's name, or the watch's label.
    search_name: str | None = None
    search_color: str | None = None
    # The search on the site itself (`urls.search_url`), for "open the search".
    search_link: str | None = None
    watch_id: int | None = None
    typical_price_cents: int | None = None
    # Percent under the typical price (negative: over), as `deals.deal_percent` gives it.
    deal_pct: int | None = None
    # For a price drop: what it cost before.
    previous_price_cents: int | None = None
    # When the seller placed it (from the listing page), and when we first saw it.
    posted_at: int | None = None
    detected_at: int | None = None
    silent: bool = False
    # The platform's id of a message already sent about this listing: edit that one.
    edit_ref: str | None = None


@dataclass(frozen=True, slots=True)
class AiView:
    """The AI verdict as lines a person reads. The price is always labelled an estimate."""

    decision: Literal["alert", "maybe", "skip"]
    headline: str
    summary: str | None
    price: str | None
    red_flags: tuple[str, ...]
    ask: str | None
    disclaimer: str


@dataclass(frozen=True, slots=True)
class ListingView:
    """Everything a channel shows about one alert, already decided, worded and clipped."""

    outbox_id: int
    kind: AlertKind
    language: Language
    item_id: str
    dedup_key: str
    site: SiteKey
    site_name: str
    title: str
    url: str
    app_url: str
    search_link: str | None
    photos: tuple[str, ...]
    # "€ 275", "Bieden vanaf € 50", "Gratis": the price as the listing states it.
    price: str
    price_cents: int | None
    previous_price: str | None
    # "Prijs 8% verlaagd", "Gereserveerd": why this alert exists, when it is not a new find.
    headline: str | None
    # "32% onder de gebruikelijke prijs" when the price is notably low.
    deal_badge: str | None
    deal_pct: int | None
    tier: Tier
    # "Hoogste bod € 40 · 3 biedingen", for listings that take bids.
    bids: str | None
    condition: str | None
    delivery: str | None
    # "Utrecht · 4 km"
    place: str | None
    # "Thomas · Particulier · Geverifieerd · 3 jaar actief"
    seller: str | None
    seller_id: int | None
    # "Topadvertentie", the seller's sticker, "Gezocht".
    tags: tuple[str, ...]
    # "Gevonden 9 s na plaatsen", only when the placement time is known.
    speed: str | None
    ai: AiView | None
    ai_pending: str | None
    ai_offered: bool
    search_id: int | None
    search_name: str | None
    watch_id: int | None
    accent: int
    silent: bool
    edit_ref: str | None

    @property
    def available(self) -> bool:
        """Still for sale as far as we know: actions like hide or watch make sense."""
        return self.kind not in UNAVAILABLE_KINDS

    @property
    def market(self) -> str:
        """The index the listing and its seller live in: 2dehands and 2ememain are one."""
        return self.dedup_key.split(":", 1)[0]

    @property
    def details(self) -> list[str]:
        """The fact lines under the title, in reading order, without the empty ones."""
        facts = " · ".join(part for part in (self.condition, self.delivery) if part)
        return [line for line in (facts, self.place, self.seller, " · ".join(self.tags)) if line]

    @property
    def first_line(self) -> str:
        """Price, badge and title as plain text: the line a phone's lock screen shows."""
        parts = [self.price, self.deal_badge, self.title]
        line = " · ".join(part for part in parts if part)
        return f"{self.headline}: {line}" if self.headline else line

    def text(self, key: str, /, **values: object) -> str:
        """A fixed string in this alert's language."""
        return t(key, self.language, **values)


# --- Formatting -------------------------------------------------------------------------


def format_money(cents: int, language: Language) -> str:
    """Euros the way each language writes them: € 1.250 (nl), €1,250 (en), 1 250 € (fr).

    Whole euros drop the cents, as Marktplaats' own list does; anything else shows two.
    """
    sign = "-" if cents < 0 else ""
    euros, rest = divmod(abs(cents), 100)
    thousands = {"nl": ".", "en": ",", "fr": "\u202f"}[language]
    decimal = "." if language == "en" else ","
    amount = f"{euros:,}".replace(",", thousands)
    if rest:
        amount += f"{decimal}{rest:02d}"
    if language == "fr":
        return f"{sign}{amount}\u00a0€"
    if language == "en":
        return f"{sign}€{amount}"
    return f"{sign}€\u00a0{amount}"


def format_distance(metres: int, language: Language) -> str:
    """ "800 m", "4,2 km", "37 km": precise near by, rounded further away."""
    if metres < 1000:  # noqa: PLR2004 - a kilometre
        return t("alert.distance.m", language, n=max(0, round(metres, -1)))
    km = metres / 1000
    if km < 10:  # noqa: PLR2004 - one decimal under ten
        text = f"{km:.1f}".removesuffix(".0")
        if language != "en":
            text = text.replace(".", ",")
        return t("alert.distance.km", language, n=text)
    return t("alert.distance.km", language, n=round(km))


def plural(key: str, language: Language, n: int, **values: object) -> str:
    """`key.one` or `key.other` with `n` filled in. French counts 0 as singular."""
    one = n <= 1 if language == "fr" else n == 1
    return t(f"{key}.{'one' if one else 'other'}", language, n=n, **values)


def clip(text: str | None, limit: int) -> str | None:
    """Whitespace collapsed and cut at `limit` with an ellipsis, or None when empty."""
    if not text:
        return None
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def parse_colour(value: str | None) -> int | None:
    """A "#rrggbb" search colour as an integer, or None if it is not one."""
    if not value or not re.fullmatch(r"#?[0-9a-fA-F]{6}", value.strip()):
        return None
    return int(value.strip().removeprefix("#"), 16)


_PRICE_WORDS: Final[dict[PriceType, str]] = {
    "FAST_BID": "alert.price.bid",
    "FREE": "alert.price.free",
    "SEE_DESCRIPTION": "alert.price.see_description",
    "NOTK": "alert.price.notk",
    "ON_REQUEST": "alert.price.on_request",
    "EXCHANGE": "alert.price.exchange",
    "RESERVED": "alert.price.reserved",
}


def price_text(price_type: PriceType, cents: int | None, language: Language) -> str:
    """The price as the listing states it, worded for its type."""
    if price_type == "MIN_BID":
        if cents:
            return t("alert.price.min_bid", language, price=format_money(cents, language))
        return t("alert.price.bid", language)
    if price_type in _PRICE_WORDS:
        return t(_PRICE_WORDS[price_type], language)
    if cents is None:
        return t("alert.price.unknown", language)
    return format_money(cents, language)


# --- Building the view ------------------------------------------------------------------


def view(alert: Alert) -> ListingView:
    """Decide how one alert reads."""
    listing, detail, language = alert.listing, alert.detail, alert.language
    price_type: PriceType = listing.price_type
    if detail is not None and detail.price_type != "UNKNOWN":
        price_type = detail.price_type
    cents = detail.price_cents if detail and detail.price_cents is not None else None
    cents = cents if cents is not None else listing.price_cents
    has_amount = price_type in {"FIXED", "MIN_BID", "UNKNOWN"} and cents is not None
    tier = tier_for(alert.deal_pct) if has_amount else "normal"
    photos = (detail.photo_urls if detail and detail.photo_urls else ()) or listing.photo_urls

    # The listing's own address when it has one, so a sample alert can point at a real
    # search; the app link only exists for a real listing page.
    url = listing.url if listing.url.startswith("https://") else ""
    url = url or urls.listing_url(listing.site, listing.item_id)
    accent = parse_colour(alert.search_color) or BRAND_COLOUR
    if tier != "normal":
        accent = DEAL_COLOUR
    if alert.kind in UNAVAILABLE_KINDS:
        accent = INK_COLOUR

    return ListingView(
        outbox_id=alert.outbox_id,
        kind=alert.kind,
        language=language,
        item_id=listing.item_id,
        dedup_key=listing.dedup_key,
        site=listing.site,
        site_name=SITE_NAMES[listing.site],
        title=clip(listing.title, MAX_TITLE) or listing.item_id,
        url=url,
        app_url=(
            urls.app_listing_url(listing.site, listing.item_id)
            if urls.listing_id_of_url(url) == listing.item_id
            else url
        ),
        search_link=alert.search_link,
        photos=photos,
        price=price_text(price_type, cents, language),
        price_cents=cents if has_amount else None,
        previous_price=(
            format_money(alert.previous_price_cents, language)
            if alert.kind == "price_drop" and alert.previous_price_cents is not None
            else None
        ),
        headline=_headline(alert, cents),
        deal_badge=(
            t("alert.deal.under", language, pct=alert.deal_pct)
            if tier != "normal" and alert.kind != "price_drop"
            else None
        ),
        deal_pct=alert.deal_pct if has_amount else None,
        tier=tier,
        bids=_bids(detail, language),
        condition=clip(listing.condition or listing.attributes.get("condition"), MAX_FACT),
        delivery=clip(listing.delivery, MAX_FACT),
        place=_place(listing, language),
        seller=_seller(alert),
        seller_id=listing.seller_id,
        tags=_tags(listing, language),
        speed=_speed(alert),
        ai=ai_view(alert.verdict, language) if alert.verdict else None,
        ai_pending=t("alert.ai.pending", language)
        if alert.ai_pending and not alert.verdict
        else None,
        ai_offered=alert.ai_offered and alert.verdict is None and not alert.ai_pending,
        search_id=alert.search_id,
        search_name=clip(alert.search_name, MAX_SEARCH_NAME),
        watch_id=alert.watch_id,
        accent=accent,
        silent=alert.silent,
        edit_ref=alert.edit_ref,
    )


def _headline(alert: Alert, cents: int | None) -> str | None:  # noqa: PLR0911 - one per kind
    language = alert.language
    match alert.kind:
        case "price_drop":
            before = alert.previous_price_cents
            if before and cents is not None and before > cents:
                pct = round((before - cents) * 100 / before)
                return t("alert.kind.price_drop", language, pct=pct)
            return t("alert.kind.price_drop_plain", language)
        case "reserved":
            return t("alert.kind.reserved", language)
        case "unreserved":
            return t("alert.kind.unreserved", language)
        case "gone":
            return t("alert.kind.gone", language)
        case "seller_upload":
            name = clip(alert.listing.seller_name, MAX_FACT)
            if name:
                return t("alert.kind.seller_upload", language, seller=name)
            return t("alert.kind.seller_upload_unnamed", language)
        case _:
            return None


def _bids(detail: ListingDetail | None, language: Language) -> str | None:
    if detail is None or not detail.bid_count:
        return None
    count = plural("alert.bid.count", language, detail.bid_count)
    if detail.highest_bid_cents is None:
        return count
    highest = t(
        "alert.bid.highest", language, price=format_money(detail.highest_bid_cents, language)
    )
    return f"{highest} · {count}"


def _place(listing: Listing, language: Language) -> str | None:
    distance = (
        format_distance(listing.distance_m, language)
        if listing.distance_m is not None and listing.distance_m >= 0
        else None
    )
    parts = [clip(listing.city, MAX_FACT), distance]
    return " · ".join(part for part in parts if part) or None


def _seller(alert: Alert) -> str | None:
    listing, detail, language = alert.listing, alert.detail, alert.language
    business = listing.seller_business or bool(detail and detail.seller_business)
    verified = listing.seller_verified or bool(detail and detail.seller_verified)
    name = listing.seller_name or (detail.seller_name if detail else None)
    # Measured from when we found it, so a retried alert does not age the seller.
    found = datetime.fromtimestamp(alert.detected_at, tz=UTC) if alert.detected_at else None
    parts = [
        clip(name, MAX_FACT),
        t("alert.seller.business" if business else "alert.seller.private", language),
        t("alert.seller.verified", language) if verified else None,
        account_age(detail.seller_since if detail else None, language, now=found),
    ]
    return " · ".join(part for part in parts if part)


def account_age(
    since: datetime | None, language: Language, *, now: datetime | None = None
) -> str | None:
    """ "Nieuw account" under a month, then months, then years."""
    if since is None:
        return None
    days = ((now or datetime.now(UTC)) - since).days
    if days < NEW_ACCOUNT_DAYS:
        return t("alert.seller.age_new", language)
    if days < 365:  # noqa: PLR2004 - a year
        return plural("alert.seller.age_months", language, days // 30)
    return plural("alert.seller.age_years", language, days // 365)


def _tags(listing: Listing, language: Language) -> tuple[str, ...]:
    tags = []
    if listing.is_wanted:
        tags.append(t("alert.tag.wanted", language))
    if listing.promoted:
        tags.append(t("alert.tag.promoted", language))
    if sticker := clip(listing.opval_sticker, MAX_FACT):
        tags.append(f"“{sticker}”")
    return tuple(tags)


def _speed(alert: Alert) -> str | None:
    posted = alert.posted_at
    if posted is None and alert.detail and alert.detail.posted_at:
        posted = int(alert.detail.posted_at.timestamp())
    if posted is None or alert.detected_at is None or alert.kind != "listing":
        return None
    seconds = alert.detected_at - posted
    if seconds < 0 or seconds > MAX_SPEED_S:
        return None
    if seconds < 60:  # noqa: PLR2004 - a minute
        return t("alert.speed.seconds", alert.language, n=seconds)
    return t("alert.speed.minutes", alert.language, n=seconds // 60)


def ai_view(verdict: Verdict, language: Language) -> AiView:
    """The verdict as lines: decision, summary, estimated price, red flags, a question."""
    low, high = verdict.fair_price_low_cents, verdict.fair_price_high_cents
    price = None
    if low is not None and high is not None:
        if low == high:
            price = t("alert.ai.fair_price_single", language, price=format_money(low, language))
        else:
            price = t(
                "alert.ai.fair_price",
                language,
                low=format_money(low, language),
                high=format_money(high, language),
            )
        if verdict.price_label != "unknown":
            price += f" ({t(f'alert.ai.label.{verdict.price_label}', language)})"
    return AiView(
        decision=verdict.decision,
        headline=t(f"alert.ai.decision.{verdict.decision}", language),
        summary=clip(verdict.summary, MAX_AI_TEXT),
        price=price,
        red_flags=tuple(
            t("alert.ai.red_flag", language, flag=clip(flag, MAX_AI_TEXT))
            for flag in verdict.red_flags[:MAX_RED_FLAGS]
        ),
        ask=(
            t("alert.ai.ask", language, question=clip(verdict.ask_seller, MAX_AI_TEXT))
            if verdict.ask_seller
            else None
        ),
        disclaimer=t("alert.ai.disclaimer", language),
    )


# --- Bundling ---------------------------------------------------------------------------


def bundle(
    views: list[ListingView], bundling: Bundling, *, digest_after: int
) -> list[list[ListingView]]:
    """Group a batch into messages: a list of one is a full alert, more is a digest.

    Only new finds from searches are ever bundled. Price drops, sales and edits are about
    one listing someone chose to follow, and each keeps its own message.
    """
    finds = [v for v in views if v.kind == "listing" and v.edit_ref is None]
    groups: list[list[ListingView]] = [[v] for v in views if v not in finds]
    if bundling == "single" or len(finds) <= 1:
        return [*([v] for v in finds), *groups]
    if bundling == "round":
        return [finds, *groups]
    alone, rest = finds[:digest_after], finds[digest_after:]
    digest = [rest] if len(rest) > 1 else [[v] for v in rest]
    return [*([v] for v in alone), *digest, *groups]


def parse_bundling(value: object) -> Bundling:
    """A destination's `bundle` setting, defaulting to `auto`."""
    return next((known for known in BUNDLINGS if known == value), "auto")
