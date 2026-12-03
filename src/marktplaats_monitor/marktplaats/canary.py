"""The weekly live check: does Marktplaats still answer the way this app reads it?

Marktplaats changes its site without notice, and the usual way a monitor dies is quietly:
it keeps running, keeps getting 200s, and stops finding anything. So this checks the
things the app relies on, on all three sites: that the `offeredSince` window still
narrows a search (without it, paid ads fill every page), that rows still carry the
fields an alert shows, and that the listing endpoint still gives an exact placement time
inside that window.

Run with `python -m marktplaats_monitor.marktplaats.canary [site ...]`. Exits non-zero,
listing each problem, when anything drifted.
"""

from __future__ import annotations

import asyncio
import sys
import time
from datetime import UTC, datetime, timedelta
from typing import Final, get_args

from marktplaats_monitor.marktplaats.client import MarktplaatsClient, SearchPage
from marktplaats_monitor.marktplaats.errors import MarketError
from marktplaats_monitor.marktplaats.models import SiteKey
from marktplaats_monitor.marktplaats.transport import HttpxTransport
from marktplaats_monitor.marktplaats.urls import SearchSpec

# The busiest category on each site, so an hour's window is never empty: Huis en
# Inrichting in the Netherlands, Auto-onderdelen in Belgium (measured December 2026).
_BUSY_L1: Final[dict[SiteKey, int]] = {"nl": 504, "be-nl": 2600, "be-fr": 2600}
_WINDOW: Final = timedelta(hours=1)
# Clocks differ a little, and the index trails placement by seconds.
_SLACK: Final = timedelta(minutes=5)
# Polite spacing between the handful of requests a run makes.
_GAP_S: Final = 2.0


async def check_site(
    client: MarktplaatsClient, site: SiteKey, *, gap_s: float = _GAP_S
) -> list[str]:
    """Every way the site's answers have drifted from what the app expects. Empty is good."""
    spec = SearchSpec(site=site, l1_category_id=_BUSY_L1[site])
    since = datetime.now(UTC) - _WINDOW
    windowed = await client.search(spec, since_ms=int(since.timestamp() * 1000))
    if not windowed.listings:
        return ["a busy category had no new listings in the last hour; offeredSince may be broken"]
    await asyncio.sleep(gap_s)
    everything = await client.search(spec, since_ms=None)
    problems = page_problems(windowed)
    if windowed.total >= everything.total:
        problems.append(
            f"offeredSince no longer narrows a search ({windowed.total} with, "
            f"{everything.total} without)"
        )

    first = windowed.listings[0]
    await asyncio.sleep(gap_s)
    detail = await client.listing(site, first.item_id)
    if detail.posted_at is None:
        problems.append(f"listing {first.item_id} has no placement time any more")
    elif detail.posted_at < since - _SLACK:
        problems.append(
            f"listing {first.item_id} was placed {detail.posted_at:%Y-%m-%d %H:%M}, "
            "outside the offeredSince window it was found in"
        )
    if detail.title is None or detail.seller_since is None:
        problems.append(f"the listing page of {first.item_id} no longer names title or seller")
    return problems


def page_problems(page: SearchPage) -> list[str]:
    """What is missing or wrong in a page of rows."""
    rows = page.listings
    problems: list[str] = []
    if page.skipped:
        problems.append(f"{page.skipped} of {page.skipped + len(rows)} rows could not be read")
    if any(not row.url.startswith("https://") for row in rows):
        problems.append("listing links are not absolute")
    if unknown := {row.item_id for row in rows if row.price_type == "UNKNOWN"}:
        problems.append(f"price types this app does not know, e.g. on {sorted(unknown)[0]}")
    if not any(row.photo_urls for row in rows):
        problems.append("no listing has photos any more")
    if not any(row.city for row in rows):
        problems.append("no listing has a city any more")
    if not any(row.seller_id for row in rows):
        problems.append("no listing names its seller any more")
    if not any(row.condition or row.delivery for row in rows):
        problems.append("no listing has a condition or delivery any more")
    return problems


async def _run(sites: list[SiteKey]) -> int:
    transport = HttpxTransport()
    client = MarktplaatsClient(transport, requests_per_s=1.0)
    failed = False
    try:
        for site in sites:
            started = time.monotonic()
            try:
                problems = await check_site(client, site)
            except MarketError as exc:
                problems = [f"{type(exc).__name__}: {exc}"]
            for problem in problems:
                print(f"{site}: {problem}", file=sys.stderr)
            if not problems:
                print(
                    f"{site}: search, time window, rows and listing page all read fine "
                    f"({time.monotonic() - started:.1f}s)"
                )
            failed = failed or bool(problems)
            await asyncio.sleep(_GAP_S)
    finally:
        await transport.aclose()
    return 1 if failed else 0


def _sites(argv: list[str]) -> list[SiteKey]:
    known: tuple[SiteKey, ...] = get_args(SiteKey)
    chosen = [site for site in known if site in argv] if argv else list(known)
    if unknown := set(argv) - set(known):
        raise SystemExit(f"unknown site {sorted(unknown)}; choose from {list(known)}")
    return chosen


if __name__ == "__main__":
    sys.exit(asyncio.run(_run(_sites(sys.argv[1:]))))
