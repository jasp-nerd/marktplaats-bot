"""Fill a fresh database with invented searches, finds and history, for screenshots and demos.

    uv run python scripts/seed_demo.py /tmp/demo.db
    MARKTPLAATS_MONITOR_DB_PATH=/tmp/demo.db MARKTPLAATS_MONITOR_FETCH_MODE=mock \\
        MARKTPLAATS_MONITOR_MOCK_SCENARIO_DIR=scripts/demo/mock uv run marktplaats-monitor run

Run the app that way, with the mock scenario: it answers every search with an empty
Marktplaats search page (in the real response shape), so the demo never talks to
Marktplaats, and nothing new is ever found or announced. Each search's last check is set two
hours back as well, so even without the mock its first real check would only record what is
there (a check after more than an hour's gap is silent).

The places for alerts reach nobody: an ntfy topic and a webhook on this computer's discard
port (127.0.0.1:9, where nothing listens), a Telegram chat id with no bot token to send it
with, and a Discord destination that is switched off and whose address is not a real
webhook. Updates are not looked for, so the demo makes no request to GitHub either.

Every listing, seller and price is made up, and so are the photos (AI-generated, in
docs/media/demo/). They are stored in the database as small data: URLs, so the dashboard
shows them without any server or network: the simplest thing that works offline.

Finds are judged by the app's own filters (`engine.judge`) and written through the
repository the way a real check writes them, each at its own moment over the last month, so
the typical prices, deal badges, Skipped tab and stats come out as the app would compute
them. A few direct statements afterwards fill in what a month of real checks would leave
behind (delivery results, check counts). That shortcut is fine for a throwaway demo file and
is exactly why this lives in scripts/ rather than in the app.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import random
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from marktplaats_monitor.ai.judge import Requirement, Verdict
from marktplaats_monitor.db import Database, Repo, apply_pending
from marktplaats_monitor.db.models import Decision, Search, market_of
from marktplaats_monitor.engine.judge import Context, judge
from marktplaats_monitor.marktplaats import urls
from marktplaats_monitor.marktplaats.models import Listing, ListingDetail, PriceType
from marktplaats_monitor.rules import SearchDraft, SearchFilters
from marktplaats_monitor.web.views import COLORS

ROOT = Path(__file__).resolve().parents[1]
PHOTOS = ROOT / "docs" / "media" / "demo"
DAY_S = 86_400
# How often a search is checked, for the stats page's checks per day.
INTERVAL_S = 5
# Skipped listings are only kept a week by the app; older ones would be pruned at start.
SKIPPED_FOR_DAYS = 7
# The paused search was paused this many days ago: no finds and no checks since.
PAUSED_FOR_DAYS = 3
# Nothing found in the last 20 minutes: had a neighbour found something within the
# watchdog's 15 minutes, the quiet searches on its site would start as behind.
QUIET_S = 20 * 60
# How often an invented listing is an auction, from a verified seller, or paid to be on top.
AUCTION_SHARE = 0.15
VERIFIED_SHARE = 0.6
PROMOTED_SHARE = 0.05
AI_MODEL = "anthropic/claude-haiku-5.5"


@dataclass(frozen=True)
class Offer:
    """One kind of listing a search finds: a title and the price range it goes for."""

    title: str
    low_eur: int
    high_eur: int
    condition: str = "Gebruikt"
    price_type: PriceType = "FIXED"


@dataclass(frozen=True)
class DemoSearch:
    name: str
    url: str
    photo: str
    offers: tuple[Offer, ...]
    cities: tuple[str, ...]
    radius_km: int
    filters: SearchFilters = field(default_factory=SearchFilters)
    per_day: tuple[int, int] = (0, 3)
    wish: str | None = None
    paused: bool = False
    # Finds in the last hour, so the top of the feed shows this search.
    fresh: int = 0


SEARCHES: tuple[DemoSearch, ...] = (
    DemoSearch(
        name="Racefiets onder € 400",
        url="https://www.marktplaats.nl/l/fietsen-en-brommers/fietsen-racefietsen/"
        "#postcode:3511AB|distanceMeters:25000",
        photo="racefiets",
        offers=(
            Offer("Stalen racefiets, 56 cm, net nagekeken", 180, 320),
            Offer("Gazelle Champion Mondial racefiets, framemaat 57", 220, 380),
            Offer("Koga Miyata racefiets, Shimano 105", 300, 520),
            Offer("Vintage racefiets, groen, 58 cm", 150, 280),
            Offer("Racefiets aluminium, 55 cm, Shimano Tiagra", 260, 450),
            Offer("Racefiets onderdelen: wielset en zadel", 40, 90),
        ),
        cities=("Utrecht", "Zeist", "Nieuwegein", "Houten", "Bilthoven", "Maarssen"),
        radius_km=25,
        filters=SearchFilters(max_price_cents=40_000, exclude_terms=("onderdelen", "kinderfiets")),
        per_day=(1, 4),
        fresh=3,
        wish="Racefiets voor iemand van 1,80 m (framemaat 55 tot 57), liefst Shimano 105, "
        "geen damesfiets of losse onderdelen.",
    ),
    DemoSearch(
        name="Bakfiets Amsterdam",
        url="https://www.marktplaats.nl/q/bakfiets/#postcode:1012AB|distanceMeters:15000",
        photo="bakfiets",
        offers=(
            Offer("Bakfiets met huif en twee bankjes", 450, 900),
            Offer("Elektrische bakfiets, accu 400 Wh", 900, 1600),
            Offer("Houten bakfiets, 3 kinderen, regenhoes", 380, 750),
        ),
        cities=("Amsterdam", "Amstelveen", "Diemen", "Zaandam"),
        radius_km=15,
        filters=SearchFilters(max_price_cents=120_000),
        per_day=(0, 2),
    ),
    DemoSearch(
        name="Kinderwagen",
        url="https://www.marktplaats.nl/q/kinderwagen/#postcode:3011AA|distanceMeters:10000",
        photo="kinderwagen",
        offers=(
            Offer("Kinderwagen met reiswieg en buggyzitje", 90, 220),
            Offer("Combi kinderwagen antraciet, compleet", 120, 260, "Zo goed als nieuw"),
            Offer("Kinderwagen, weinig gebruikt, met voetenzak", 80, 180),
        ),
        cities=("Rotterdam", "Schiedam", "Capelle aan den IJssel", "Barendrecht"),
        radius_km=10,
        filters=SearchFilters(max_price_cents=25_000, skip_business=True),
        per_day=(0, 3),
    ),
    DemoSearch(
        name="LEGO Technic",
        url="https://www.marktplaats.nl/q/lego+technic/",
        photo="lego-kraan",
        offers=(
            Offer("LEGO Technic kraanwagen, compleet met boekje", 35, 90),
            Offer("LEGO Technic doos vol losse onderdelen, 2 kg", 25, 60),
            Offer("LEGO Technic bouwkraan, gebouwd, zonder doos", 40, 110),
            Offer("LEGO Technic graafmachine", 30, 80, price_type="MIN_BID"),
        ),
        cities=("Eindhoven", "Tilburg", "Den Haag", "Groningen", "Arnhem", "Zwolle"),
        radius_km=0,
        filters=SearchFilters(max_price_cents=15_000),
        per_day=(1, 3),
    ),
    DemoSearch(
        name="iPhone 15, 128 GB",
        url="https://www.marktplaats.nl/q/iphone+15+128gb/",
        photo="telefoon",
        offers=(
            Offer("iPhone 15 128GB blauw, accu 94%", 420, 560, "Zo goed als nieuw"),
            Offer("iPhone 15 128 GB, met hoesje en lader", 390, 520),
            Offer("iPhone 15 128GB scherm kapot", 180, 260),
        ),
        cities=("Amersfoort", "Leiden", "Haarlem", "Breda", "Nijmegen"),
        radius_km=0,
        filters=SearchFilters(
            min_price_cents=30_000,
            max_price_cents=55_000,
            exclude_terms=("kapot", "defect", "scherm*"),
            skip_business=True,
        ),
        per_day=(1, 4),
        fresh=1,
    ),
    DemoSearch(
        name="Eiken eettafel",
        url="https://www.marktplaats.nl/q/eettafel+eiken/#postcode:5611AA|distanceMeters:25000",
        photo="eettafel",
        offers=(
            Offer("Eiken eettafel met 6 stoelen", 150, 380),
            Offer("Massief eiken eettafel 180 x 90", 120, 300),
            Offer("Eettafel eiken, gratis af te halen", 0, 0, price_type="FREE"),
        ),
        cities=("Eindhoven", "Veldhoven", "Best", "Helmond"),
        radius_km=25,
        filters=SearchFilters(max_price_cents=30_000),
        per_day=(0, 2),
        paused=True,
    ),
    DemoSearch(
        name="Gazelle damesfiets Gent",
        url="https://www.2dehands.be/q/gazelle+damesfiets/#postcode:9000|distanceMeters:15000",
        photo="damesfiets",
        offers=(
            Offer("Gazelle damesfiets, 7 versnellingen, met mand", 120, 260),
            Offer("Gazelle Orange damesfiets 53 cm", 180, 340),
            Offer("Damesfiets Gazelle, zwart, nieuwe banden", 140, 280),
        ),
        cities=("Gent", "Merelbeke", "Destelbergen", "Lochristi"),
        radius_km=15,
        filters=SearchFilters(max_price_cents=25_000),
        per_day=(0, 3),
        fresh=1,
    ),
    DemoSearch(
        name="Fauteuil vintage Bruxelles",
        url="https://www.2ememain.be/q/fauteuil+vintage/#postcode:1000|distanceMeters:10000",
        photo="fauteuil",
        offers=(
            Offer("Fauteuil vintage en velours", 60, 180),
            Offer("Fauteuil scandinave années 60", 120, 320),
            Offer("Fauteuil cocktail, tissu bouclé", 80, 220),
        ),
        cities=("Bruxelles", "Ixelles", "Uccle", "Schaerbeek", "Etterbeek"),
        radius_km=10,
        filters=SearchFilters(max_price_cents=25_000),
        per_day=(0, 2),
    ),
)

SELLERS: tuple[str, ...] = (
    "Anouk",
    "Bram",
    "Daan",
    "Esther",
    "Fleur",
    "Hans",
    "Ilse",
    "Jeroen",
    "Kim",
    "Lotte",
    "Mehmet",
    "Noor",
    "Pieter",
    "Sanne",
    "Thijs",
    "Wouter",
    "Yasmina",
    "Fietshandel De Spaak",
)
BUSINESS = "Fietshandel De Spaak"
DELIVERY = ("Ophalen", "Ophalen of Verzenden", "Verzenden")


def data_url(name: str) -> str:
    """A demo photo as a data: URL, so the dashboard needs nothing else to show it."""
    raw = (PHOTOS / f"{name}.webp").read_bytes()
    return "data:image/webp;base64," + base64.b64encode(raw).decode("ascii")


def invent(search: DemoSearch, item_id: int, rng: random.Random, photo: str) -> tuple[Listing, int]:
    """A listing this search could plausibly find, and its seller's id."""
    offer = rng.choice(search.offers)
    seller = rng.choice(SELLERS)
    seller_id = 10_000_000 + SELLERS.index(seller) * 7919
    price_type = offer.price_type
    if price_type == "FIXED" and rng.random() < AUCTION_SHARE:
        price_type = "FAST_BID"
    euros = rng.randint(offer.low_eur, offer.high_eur) if offer.high_eur else 0
    # Asking prices end in 0 or 5, as people type them.
    price_cents = None if price_type == "FAST_BID" else (euros - euros % 5) * 100
    site = urls.parse_search_url(search.url).site
    item = f"m{item_id}"
    return (
        Listing(
            item_id=item,
            site=site,
            title=offer.title,
            url=urls.listing_url(site, item),
            price_cents=price_cents,
            price_type=price_type,
            city=rng.choice(search.cities),
            country_code="NL" if site == "nl" else "BE",
            distance_m=rng.randint(1, search.radius_km) * 1000 if search.radius_km else None,
            seller_id=seller_id,
            seller_name=seller,
            seller_verified=rng.random() < VERIFIED_SHARE,
            seller_business=seller == BUSINESS,
            photo_urls=(photo,),
            condition=offer.condition,
            delivery=rng.choice(DELIVERY),
            attributes={"condition": offer.condition},
            promoted=rng.random() < PROMOTED_SHARE,
        ),
        seller_id,
    )


def verdict_for(listing: Listing, rng: random.Random) -> Verdict:
    """An AI verdict as the racefiets search's wish could have had one, true to the title."""
    price = listing.price_cents or 25_000
    title = listing.title
    size: Literal["met", "unmet", "unknown"]
    decision: Literal["alert", "maybe", "skip"]
    if "58 cm" in title:
        decision, size = "skip", "unmet"
        summary = "Frame van 58 cm, te groot voor iemand van 1,80 m."
    elif any(frame in title for frame in ("55 cm", "56 cm", "57")):
        decision, size = "alert", "met"
        summary = "Racefiets in jouw maat, voor een redelijke prijs."
    else:
        decision, size = "maybe", "unknown"
        summary = "Mogelijk geschikt, maar de framemaat staat er niet bij."
    return Verdict(
        decision=decision,
        summary=summary,
        reasons=(summary,),
        requirements=(
            Requirement(text="Framemaat 55 tot 57", status=size),
            Requirement(text="Shimano 105", status="met" if "105" in title else "unknown"),
            Requirement(text="Geen damesfiets", status="met"),
        ),
        fair_price_low_cents=price * 85 // 100 // 1000 * 1000,
        fair_price_high_cents=price * 120 // 100 // 1000 * 1000,
        price_label="good" if decision == "alert" else "fair",
        red_flags=(),
        ask_seller="Wanneer is hij voor het laatst onderhouden?",
        model=AI_MODEL,
        cost_usd=0.0003,
        ms=rng.randint(2800, 4600),
    )


async def add_destinations(repo: Repo) -> None:
    """Places for alerts that look real on the Alerts page and reach nobody."""
    await repo.destinations.add(
        kind="ntfy",
        name="Mijn telefoon",
        # The discard port on this computer: nothing listens, nothing leaves it.
        config={"server": "http://127.0.0.1:9", "topic": "demo", "silent_tiers": ["normal"]},
    )
    # A chat id that exists nowhere, and no bot token to send with.
    await repo.destinations.add(kind="telegram", name="Telegram", config={"chat_id": "1000001"})
    await repo.destinations.add(
        kind="webhook", name="Home Assistant", config={"url": "http://127.0.0.1:9/demo"}
    )
    discord = await repo.destinations.add(
        kind="discord",
        name="Discord #vondsten",
        config={"url": "https://discord.com/api/webhooks/0/not-a-real-webhook"},
    )
    # Off from the start, the way a webhook someone deleted ends up: it shows what a broken
    # place looks like and never posts to Discord.
    await repo.destinations.deactivate(discord, "Discord says this webhook no longer exists")


async def add_searches(repo: Repo) -> list[tuple[Search, DemoSearch]]:
    added = []
    for index, demo in enumerate(SEARCHES):
        spec = urls.parse_search_url(demo.url)
        draft = SearchDraft(
            name=demo.name,
            source_url=urls.search_url(spec),
            spec=spec,
            interval_s=INTERVAL_S,
            filters=demo.filters,
            color=COLORS[index % len(COLORS)],
            ai_wish=demo.wish,
            ai_mode="annotate" if demo.wish else "off",
        )
        search_id = await repo.searches.add(draft, paused=demo.paused)
        search = await repo.searches.get(search_id)
        assert search is not None
        added.append((search, demo))
    return added


async def seed(path: Path, *, days: int, rng: random.Random) -> None:
    now = int(time.time())
    photos = {demo.photo: data_url(demo.photo) for demo in SEARCHES}
    async with Database(path) as db:
        await apply_pending(db)
        repo = Repo(db)
        await add_destinations(repo)
        searches = await add_searches(repo)

        # Every find of every search, planned first and stored oldest first, so the feed's
        # order (by when each was stored) is by time.
        item_id = 2_401_000_000
        planned: list[tuple[int, Search, DemoSearch, Listing]] = []
        for search, demo in searches:
            for day in range(days, -1, -1):
                if demo.paused and day < PAUSED_FOR_DAYS:
                    continue
                low, high = demo.per_day
                for _ in range(rng.randint(low, high + 2)):
                    item_id += rng.randint(400, 9000)
                    listing, _ = invent(demo, item_id, rng, photos[demo.photo])
                    latest = now - QUIET_S if day == 0 else now - day * DAY_S + DAY_S
                    at = rng.randint(now - day * DAY_S - DAY_S + 3600, latest)
                    planned.append((at, search, demo, listing))
            for _ in range(demo.fresh):
                item_id += rng.randint(400, 9000)
                listing, _ = invent(demo, item_id, rng, photos[demo.photo])
                planned.append((now - rng.randint(QUIET_S, 3 * QUIET_S), search, demo, listing))
        planned.sort(key=lambda row: row[0])

        sent = 0
        for at, search, demo, listing in planned:
            typical = await repo.listings.typical_price(search.id, at=at)
            context = Context(now=datetime.fromtimestamp(at, UTC), typical_price_cents=typical)
            # Found 6 to 14 seconds after it was placed, as a 5-second check finds them.
            detail = ListingDetail(
                item_id=listing.item_id,
                site=listing.site,
                posted_at=datetime.fromtimestamp(at - rng.randint(6, 14), UTC),
            )
            outcome = judge(listing, search.filters, context, detail=detail)
            if not outcome.send and at < now - SKIPPED_FOR_DAYS * DAY_S:
                continue
            decision = Decision(
                listing=listing,
                verdict="sent" if outcome.send else "skipped",
                reason=outcome.reason,
                params=outcome.params,
                detail=detail,
                typical_price_cents=typical,
                ai_pending=outcome.send and demo.wish is not None,
            )
            await repo.listings.record_check(search, [decision], at=at, window_from_ms=None)
            if outcome.send and search.wish_hash is not None:
                verdict = verdict_for(listing, rng)
                await repo.ai.record(
                    search.id,
                    listing.dedup_key,
                    wish_hash=search.wish_hash,
                    model=verdict.model,
                    decision=verdict.decision,
                    verdict=verdict.model_dump(mode="json"),
                    cost_usd=verdict.cost_usd,
                )
            sent += outcome.send

        await fill_in_history(db, searches, now=now, days=days)
        await set_the_scene(repo, searches, now=now, rng=rng)
    print(f"Demo database with {sent} finds written to {path}")


async def fill_in_history(
    db: Database, searches: list[tuple[Search, DemoSearch]], *, now: int, days: int
) -> None:
    """What a month of real checks and deliveries would have left behind."""
    # Nearly everything was delivered; a handful failed, as some always do.
    await db.execute(
        "UPDATE outbox SET status = 'sent', attempts = 1, sent_at = created_at + 2 "
        "WHERE status = 'pending'"
    )
    await db.execute(
        "UPDATE outbox SET status = 'failed', attempts = 5, sent_at = NULL, "
        "last_error = 'ntfy.sh answered 429' WHERE id % 41 = 0"
    )
    await db.execute(
        "UPDATE ai_verdicts SET created_at = ("
        "SELECT MAX(created_at) + 4 FROM search_listings sl "
        "WHERE sl.dedup_key = ai_verdicts.dedup_key)"
    )
    # A check every five seconds, all day, for the stats page's checks per day.
    for search, demo in searches:
        for day in range(days + 1):
            moment = now - day * DAY_S
            checks = (DAY_S if day else moment % DAY_S) // INTERVAL_S
            await db.execute(
                "INSERT INTO search_daily (day, search_id, checks) VALUES (?, ?, ?) "
                "ON CONFLICT(day, search_id) DO UPDATE SET checks = excluded.checks",
                (
                    datetime.fromtimestamp(moment, UTC).date().isoformat(),
                    search.id,
                    0 if demo.paused and day < PAUSED_FOR_DAYS else checks,
                ),
            )
    # Last checked two hours ago: the app's first check is then a silent catch-up, even
    # without the mock scenario.
    await db.execute(
        "UPDATE search_state SET last_check_at = ?, last_success_at = ?",
        (now - 7200, now - 7200),
    )


async def set_the_scene(
    repo: Repo, searches: list[tuple[Search, DemoSearch]], *, now: int, rng: random.Random
) -> None:
    """Something to look at on the other pages."""
    bikes, _ = searches[0]
    await repo.sellers.block(
        market_of(bikes.site), 10_999_001, name="Snelle Verkoop BV", reason="Altijd te koop"
    )
    seller_id = 10_000_000 + SELLERS.index("Pieter") * 7919
    await repo.watches.add(kind="seller", site="nl", target_id=str(seller_id), label="Pieter")
    item = "m2400123456"
    watch = await repo.watches.add(
        kind="listing", site="nl", target_id=item, label="Koga Miyata racefiets, 56 cm"
    )
    # Checked an hour ago at its current price; the next look is a week away, so the mock
    # (which has no listing page to show) never reports it as gone.
    await repo.watches.record_check(
        watch,
        next_check_at=now + 7 * DAY_S,
        price_cents=rng.choice([39_500, 42_500]),
        price_type="FIXED",
        status="active",
    )
    await repo.settings.update(
        onboarded=True, language="nl", update_check=False, auto_update=False, keep_awake=False
    )
    # The dashboard's request for support would cover the first row of finds.
    await repo.state.set("support_opted_out", "1")
    await repo.state.heartbeat(now)


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("path", type=Path)
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()
    args.path.parent.mkdir(parents=True, exist_ok=True)
    # A fresh start, without the write-ahead log of an earlier database by this name.
    for suffix in ("", "-wal", "-shm"):
        Path(f"{args.path}{suffix}").unlink(missing_ok=True)
    asyncio.run(seed(args.path, days=args.days, rng=random.Random(args.seed)))


if __name__ == "__main__":
    main()
