"""Searches from the command line: try one, add one, list them, remove one, export finds.

`check` and `watch` take the same filter options, so a dry run judges exactly as the saved
search will: `check` prints every listing of one page with "send" or "skip" and the reason,
through the same `judge` a live check uses.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import UTC, datetime
from pathlib import Path

from marktplaats_monitor import validation
from marktplaats_monitor.cli.common import TROUBLESHOOTING, Subparsers, open_repo
from marktplaats_monitor.config import Settings
from marktplaats_monitor.db import export as exporter
from marktplaats_monitor.db.searches import DuplicateSearchError
from marktplaats_monitor.engine.judge import Context, describe, euros, judge
from marktplaats_monitor.engine.market import build_client
from marktplaats_monitor.engine.watchdog import SITE_NAMES
from marktplaats_monitor.marktplaats import urls
from marktplaats_monitor.marktplaats.client import MarktplaatsClient
from marktplaats_monitor.marktplaats.errors import (
    BlockedError,
    InvalidSearchError,
    MarketError,
    NetworkError,
    RateLimitedError,
)
from marktplaats_monitor.marktplaats.models import Listing, ListingDetail, PriceType
from marktplaats_monitor.rules import QUIET_MODES, SearchDraft, SearchFilters, checked

COMMANDS = frozenset({"check", "watch", "searches", "unwatch", "export"})

# What --price-type accepts, in the words the docs use, and the price types each means.
PRICE_TYPES: dict[str, tuple[PriceType, ...]] = {
    "fixed": ("FIXED",),
    "bid": ("MIN_BID", "FAST_BID"),
    "free": ("FREE",),
    "exchange": ("EXCHANGE",),
    "see-description": ("SEE_DESCRIPTION",),
    "notk": ("NOTK",),
}
# A dry run reads at most this many listing pages, for filters that need one.
_CHECK_DETAIL_READS = 5


def add_parsers(sub: Subparsers[argparse.ArgumentParser]) -> None:
    check = sub.add_parser(
        "check",
        help="Fetch one search once and say, for each listing, whether it would be sent and "
        "why not. Takes the same filter options as watch. Use it to prove the connection "
        "works before setting anything up.",
    )
    check.add_argument("--url", required=True, help=_URL_HELP)
    _filter_arguments(check)

    watch = sub.add_parser("watch", help="Add a search.")
    watch.add_argument("url", help=_URL_HELP)
    watch.add_argument("--name", default="", help="What to call it.")
    watch.add_argument(
        "--every", type=int, default=0, help="Seconds between checks (default from settings)."
    )
    _filter_arguments(watch)
    watch.add_argument("--color", default="", help="A colour for this search, e.g. #2d6cc0.")
    watch.add_argument("--notes", default="", help="A note for yourself.")
    watch.add_argument("--tags", default="", help="Comma-separated tags.")
    watch.add_argument(
        "--sample",
        action="store_true",
        help="Send the newest match on the first check, to see an alert arrive.",
    )
    watch.add_argument(
        "--to",
        default="",
        help="Comma-separated destination ids to notify. Without it, every active "
        "destination, including ones added later.",
    )

    sub.add_parser("searches", help="List saved searches.")
    unwatch = sub.add_parser("unwatch", help="Remove a search.")
    unwatch.add_argument("search_id", type=int)

    export = sub.add_parser("export", help="Write found listings as CSV or JSON.")
    export.add_argument("--format", choices=["csv", "json"], default="csv")
    export.add_argument("--search", type=int, default=None, help="Only this search's finds.")
    export.add_argument(
        "--output", default="-", help="File to write to. Defaults to standard output."
    )


_URL_HELP = "A marktplaats.nl, 2dehands.be or 2ememain.be search link, copied from your browser."


def _filter_arguments(parser: argparse.ArgumentParser) -> None:
    """The options `check` and `watch` share: what a search sends and what it skips."""
    parser.add_argument("--max-price", default="", help="Skip asking prices above this, in euros.")
    parser.add_argument("--min-price", default="", help="Skip asking prices below this.")
    parser.add_argument(
        "--price-type",
        default="",
        help=f"Only these kinds of price, comma-separated: {', '.join(PRICE_TYPES)}.",
    )
    parser.add_argument("--exclude", default="", help="Comma-separated words to skip.")
    parser.add_argument(
        "--include",
        default="",
        help="Comma-separated words the title must all contain; 'a|b' accepts either. "
        'A word matches longer words starting with it (fiets finds fietsen); "fiets" in '
        "double quotes means that exact word.",
    )
    parser.add_argument(
        "--in-description",
        action="store_true",
        help="Look for --include and --exclude words in the description too.",
    )
    parser.add_argument("--regex", default="", help="A regular expression the title must match.")
    parser.add_argument(
        "--private-only", action="store_true", help="Skip businesses and Admarkt ads."
    )
    parser.add_argument("--skip-promoted", action="store_true", help="Skip paid placements.")
    parser.add_argument("--keep-reserved", action="store_true", help="Also send reserved ones.")
    parser.add_argument(
        "--keep-wanted", action="store_true", help="Also send 'Gezocht' (wanted) ads."
    )
    parser.add_argument("--photos-only", action="store_true", help="Skip listings without photos.")
    parser.add_argument(
        "--max-km", default="", help="Skip listings further than this (needs a postcode)."
    )
    parser.add_argument(
        "--min-account-days",
        default="",
        help="Skip sellers whose account is younger than this many days (reads each page).",
    )
    parser.add_argument(
        "--no-bids", action="store_true", help="Skip listings someone already bid on."
    )
    parser.add_argument(
        "--deal", default="", help="Only alert at least this many percent under typical."
    )
    parser.add_argument("--quiet", default="", help="Quiet hours, e.g. 23:00-07:00.")
    parser.add_argument(
        "--quiet-mode",
        default="hold",
        choices=QUIET_MODES,
        help="During quiet hours: hold alerts until the end, drop them, send them silently, "
        "or send one summary at the end.",
    )
    parser.add_argument(
        "--wish", default="", help="What you are really after, for the optional AI verdict."
    )
    parser.add_argument(
        "--ai-mode",
        default="",
        choices=["", "annotate", "gate"],
        help="With --wish: add the verdict to alerts (annotate, the default) or hold each "
        "alert a few seconds and drop it when the AI says skip (gate).",
    )


def filters_from(args: argparse.Namespace) -> SearchFilters:
    """Turn the shared options into filters, refusing anything that will not work."""
    quiet_start = quiet_end = None
    if args.quiet.strip():
        start, separator, end = args.quiet.partition("-")
        if not separator:
            raise validation.InvalidInputError("quiet", "Write quiet hours like 23:00-07:00.")
        quiet_start, quiet_end = start, end
    scope = "title_description" if args.in_description else "title"
    km = validation.parse_count(args.max_km, field="max_km")
    return checked(
        SearchFilters,
        {
            "include_terms": args.include,
            "include_scope": scope,
            "exclude_terms": args.exclude,
            "exclude_scope": scope,
            "regex": args.regex,
            "min_price_cents": args.min_price,
            "max_price_cents": args.max_price,
            "price_types": _price_types(args.price_type),
            "skip_business": args.private_only,
            "skip_promoted": args.skip_promoted,
            "skip_reserved": not args.keep_reserved,
            "skip_wanted": not args.keep_wanted,
            "require_photos": args.photos_only,
            "max_distance_m": km * 1000 if km is not None else None,
            "seller_min_age_days": args.min_account_days,
            "skip_with_bids": args.no_bids,
            "deal_only_pct": args.deal,
            "quiet_start": quiet_start,
            "quiet_end": quiet_end,
            "quiet_mode": args.quiet_mode,
        },
    )


def _price_types(text: str) -> tuple[PriceType, ...]:
    chosen: list[PriceType] = []
    for word in validation.parse_words(text, field="price_type"):
        if word.lower() not in PRICE_TYPES:
            raise validation.InvalidInputError(
                "price_type", f"{word!r} is not a price type; use {', '.join(PRICE_TYPES)}."
            )
        chosen += PRICE_TYPES[word.lower()]
    return tuple(chosen)


async def run(settings: Settings, args: argparse.Namespace) -> int:
    match args.command:
        case "check":
            return await _cmd_check(settings, args)
        case "watch":
            return await _cmd_watch(settings, args)
        case "searches":
            return await _cmd_searches(settings)
        case "unwatch":
            return await _cmd_unwatch(settings, args.search_id)
        case _:
            return await _cmd_export(settings, args)


async def resolve(client: MarktplaatsClient, url: str) -> urls.SearchSpec:
    """A pasted link as the site reads it; read offline when the site cannot be asked.

    Raises InvalidSearchError for a link that is not a search at all.
    """
    try:
        return await client.resolve_search_url(url)
    except (NetworkError, BlockedError, RateLimitedError):
        if urls.is_short_link(url):
            raise
        return urls.parse_search_url(url)


# --- check -------------------------------------------------------------------------


async def _cmd_check(settings: Settings, args: argparse.Namespace) -> int:
    try:
        filters = filters_from(args)
    except validation.InvalidInputError as exc:
        print(exc.message, file=sys.stderr)
        return 2
    client, transport = build_client(settings)
    try:
        spec = await resolve(client, args.url)
        print(f"Site:   {SITE_NAMES[spec.site]}")
        print(f"Search: {urls.search_url(spec)}\n")
        page = await client.search(spec, since_ms=None)
        if not page.listings:
            print("Connected fine, but the search returned no listings.")
            print("Try a broader search to confirm everything works.")
            return 0
        print(f"Got {page.total} listing(s) in all. The newest {len(page.listings)}:\n")
        await _judge_page(client, list(page.listings), filters)
    except InvalidSearchError as exc:
        print(f"That link will not work: {exc}", file=sys.stderr)
        return 2
    except (BlockedError, RateLimitedError) as exc:
        print(f"Refused: {exc}\n", file=sys.stderr)
        print(
            "Marktplaats is turning this address away for a while, which is about the "
            f"address rather than your search. It usually passes. More: {TROUBLESHOOTING}",
            file=sys.stderr,
        )
        return 1
    except MarketError as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    finally:
        await transport.aclose()
    return 0


async def _judge_page(
    client: MarktplaatsClient, listings: list[Listing], filters: SearchFilters
) -> None:
    """Print each listing with what a live check would decide about it."""
    context = Context(now=datetime.now(UTC))
    reads = 0
    sent = 0
    for listing in listings:
        verdict = judge(listing, filters, context)
        detail: ListingDetail | None = None
        if verdict.needs_detail and reads < _CHECK_DETAIL_READS:
            reads += 1
            detail = await client.listing(listing.site, listing.item_id)
            verdict = judge(listing, filters, context, detail=detail)
        if verdict.send:
            sent += 1
            outcome = "SEND"
        elif verdict.needs_detail:
            outcome = "? (needs its page; the dry run reads only a few)"
        else:
            outcome = "skip: " + describe(verdict.reason or "", verdict.params, "en")
        print(f"  {listing.title}")
        print(f"    {_price(listing)}" + (f" · {listing.city}" if listing.city else ""))
        print(f"    {outcome}")
        print(f"    {listing.url}\n")
    print(f"{sent} of {len(listings)} would be sent with these filters.")
    if filters.deal_only_pct is not None:
        print("(--deal needs a history of finds, which a dry run has none of.)")


def _price(listing: Listing) -> str:
    if listing.price_cents is not None and listing.price_type in ("FIXED", "MIN_BID"):
        return euros(listing.price_cents, "en") + (
            " (bids from)" if listing.price_type == "MIN_BID" else ""
        )
    return listing.price_type.replace("_", " ").lower()


# --- watch -------------------------------------------------------------------------


def _destination_ids(text: str) -> list[int]:
    try:
        return [int(part) for part in text.split(",") if part.strip()]
    except ValueError as exc:
        raise validation.InvalidInputError(
            "to", "--to takes destination ids, like --to 1,2."
        ) from exc


def _draft(
    args: argparse.Namespace, settings: Settings, spec: urls.SearchSpec, url: str
) -> SearchDraft:
    wish = args.wish.strip() or None
    return checked(
        SearchDraft,
        {
            "name": args.name.strip() or spec.query or SITE_NAMES[spec.site],
            "source_url": url,
            "spec": spec,
            "interval_s": args.every or settings.poll_default_interval_s,
            "filters": filters_from(args),
            "color": args.color,
            "notes": args.notes,
            "tags": args.tags,
            "ai_wish": wish,
            "ai_mode": args.ai_mode or ("annotate" if wish else "off"),
            "first_run_sample": args.sample,
        },
    )


async def _cmd_watch(settings: Settings, args: argparse.Namespace) -> int:
    try:
        destination_ids = _destination_ids(args.to)
        filters_from(args)  # refused before anything is asked of Marktplaats
    except validation.InvalidInputError as exc:
        print(exc.message, file=sys.stderr)
        return 2
    client, transport = build_client(settings)
    try:
        spec = await resolve(client, args.url)
        draft = _draft(args, settings, spec, args.url)
    except InvalidSearchError as exc:
        print(f"That link will not work: {exc}", file=sys.stderr)
        return 2
    except validation.InvalidInputError as exc:
        print(exc.message, file=sys.stderr)
        return 2
    finally:
        await transport.aclose()

    async with open_repo(settings) as repo:
        known = {destination.id for destination in await repo.destinations.all()}
        if unknown := [i for i in destination_ids if i not in known]:
            print(f"No destination with id {unknown[0]}.", file=sys.stderr)
            return 2
        try:
            search_id = await repo.searches.add(draft)
        except DuplicateSearchError as exc:
            print(
                f"This search is already watched, as “{exc.existing.name}” (id {exc.existing.id}).",
                file=sys.stderr,
            )
            return 1
        if destination_ids:
            await repo.destinations.set_routes(
                "search", search_id, destination_ids, route_all=False
            )
        routed = await repo.destinations.routed("search", search_id)

    print(f"Watching “{draft.name}” (id {search_id}).")
    print(f"Checking {SITE_NAMES[spec.site]} every {draft.interval_s}s.")
    if not routed:
        print("\nNo destinations yet. Add one with: marktplaats-monitor destination discord <url>")
        print("New destinations receive this search's alerts automatically.")
    return 0


# --- searches, unwatch, export -----------------------------------------------------


async def _cmd_searches(settings: Settings) -> int:
    async with open_repo(settings) as repo:
        searches = await repo.searches.all()
        states = await repo.searches.states()
    if not searches:
        print("No searches yet.")
        return 0
    for search in searches:
        flags = " (paused)" if search.paused else ""
        state = states.get(search.id)
        every = f"every {search.interval_s}s"
        if state and state.effective_interval_s and state.effective_interval_s > search.interval_s:
            every += f" (now every {state.effective_interval_s:g}s, to stay within the budget)"
        print(f"{search.id}: {search.name}{flags}, {SITE_NAMES[search.site]}, {every}")
        print(f"    {search.source_url}")
        print(*_filter_lines(search.filters), sep="\n", end="")
    return 0


def _filter_lines(filters: SearchFilters) -> list[str]:
    lines = []
    if filters.include_terms:
        lines.append(f"    must include: {', '.join(filters.include_terms)}\n")
    if filters.exclude_terms:
        lines.append(f"    leaves out: {', '.join(filters.exclude_terms)}\n")
    if filters.max_price_cents is not None:
        lines.append(f"    at most {euros(filters.max_price_cents, 'en')}\n")
    return lines


async def _cmd_unwatch(settings: Settings, search_id: int) -> int:
    async with open_repo(settings) as repo:
        if await repo.searches.get(search_id) is None:
            print(f"No search with id {search_id}.", file=sys.stderr)
            return 1
        await repo.searches.delete(search_id)
    print(f"Removed search {search_id}.")
    return 0


async def _cmd_export(settings: Settings, args: argparse.Namespace) -> int:
    async with open_repo(settings) as repo:
        entries = await repo.feed.all_found(search_id=args.search)
    rendered = exporter.render(entries, args.format)
    if args.output == "-":
        sys.stdout.write(rendered)
        # Flushed here, so a reader that went away is a BrokenPipeError main() can handle,
        # not one at interpreter exit, which nothing can.
        sys.stdout.flush()
    else:
        await asyncio.to_thread(Path(args.output).write_text, rendered, encoding="utf-8")
        print(f"Wrote {len(entries)} listing(s) to {args.output}.", file=sys.stderr)
    return 0
