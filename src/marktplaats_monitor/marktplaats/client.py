"""Talking to Marktplaats: searches, listings, sellers, and a health check.

Every call goes through `_send`, so they all share the pacing, the block cooldown and the
error types. The care goes into two things. Reading responses: a 200 is not a promise
that the body is what was asked for, and one unreadable row must never cost the page.
And backing off: Marktplaats sits behind an AWS WAF on CloudFront that answered a burst
far above normal use with 403s for 15 to 62 seconds (measured December 2026). The limit
is per IP address and shared by all three sites, so a refusal from any host pauses every
request to all of them for 10 seconds; after that one request at a time probes whether
the block has lifted. Blocks did not grow when probed this way.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from http import HTTPStatus
from typing import Any, Final, TypeVar

from pydantic import BaseModel, ConfigDict

from marktplaats_monitor.log import get_logger
from marktplaats_monitor.marktplaats import headers as hdr
from marktplaats_monitor.marktplaats import taxonomy, urls
from marktplaats_monitor.marktplaats.errors import (
    ApiChangedError,
    BlockedError,
    InvalidSearchError,
    MalformedResponseError,
    MarketError,
    NetworkError,
    RateLimitedError,
)
from marktplaats_monitor.marktplaats.models import (
    Diagnosis,
    DiagnosisProblem,
    Listing,
    ListingDetail,
    ParseError,
    SellerProfile,
    SiteKey,
)
from marktplaats_monitor.marktplaats.parse import (
    parse_listing,
    parse_listing_detail,
    parse_seller_profile,
)
from marktplaats_monitor.marktplaats.transport import (
    Method,
    Params,
    Response,
    Transport,
    TransportError,
)
from marktplaats_monitor.marktplaats.urls import PAGE_SIZE, SearchSpec

log = get_logger(__name__)

__all__ = ["PAGE_SIZE", "MarktplaatsClient", "SearchPage"]

# A seller's listings: more pages than this is a shop, and a person reading them stops long
# before. Each page is one request.
_SELLER_PAGES: Final = 3

# How long a refusal stops every request; also how often a block is probed.
_BLOCK_PAUSE_S: Final = 10.0

# The diagnosis searches the last ten minutes of one big category: enough to prove search
# works without asking for anything heavy. Huis en Inrichting exists on all three sites.
_DIAGNOSIS_L1: Final = 504
_DIAGNOSIS_WINDOW_MS: Final = 10 * 60 * 1000

_SITE_NAMES: Final[dict[SiteKey, str]] = {
    "nl": "marktplaats.nl",
    "be-nl": "2dehands.be",
    "be-fr": "2ememain.be",
}

_T = TypeVar("_T")


class SearchPage(BaseModel):
    """One page of results, newest first. `skipped` rows could not be read at all."""

    model_config = ConfigDict(frozen=True)

    listings: tuple[Listing, ...]
    total: int
    skipped: int = 0


class _HostGate:
    """Pacing for one host, shared by every search that uses it.

    Pacing spaces requests at most `per_s` a second, in the order they asked: each caller
    reserves the next free moment and waits for it outside the lock, so searches that come
    due on the same tick leave one after another instead of all at once.
    """

    def __init__(self, per_s: float, clock: Callable[[], float]) -> None:
        self._gap_s = 1.0 / per_s
        self._clock = clock
        self._next = 0.0
        self._lock = asyncio.Lock()

    async def wait_turn(self) -> None:
        async with self._lock:
            now = self._clock()
            start = max(now, self._next)
            self._next = start + self._gap_s
        if start > now:
            await asyncio.sleep(start - now)


class _Block:
    """The cooldown after a refusal, one for the whole address: the firewall counts
    requests per IP across marktplaats.nl, 2dehands and 2ememain together."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self.blocked_until = 0.0
        self.refusals = 0

    def left(self) -> float:
        return max(0.0, self.blocked_until - self._clock())

    def refused(self, hinted_s: float | None) -> float:
        """Note a refusal and return how long to stay away."""
        self.refusals += 1
        wait = max(_BLOCK_PAUSE_S, hinted_s or 0.0)
        self.blocked_until = self._clock() + wait
        return wait

    def answered(self) -> None:
        self.refusals = 0


class MarktplaatsClient:
    """Reads search results, listings and sellers from marktplaats.nl, 2dehands and 2ememain.

    `requests_per_s` is a ceiling per host, a safety net under the engine's own request
    budget: it keeps a burst of searches that come due together from reaching the
    firewall as a burst.
    """

    def __init__(
        self,
        transport: Transport,
        *,
        requests_per_s: float = 5.0,
        keep_raw: bool = False,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._transport = transport
        self._per_s = requests_per_s
        self._keep_raw = keep_raw
        self._clock = clock
        self._gates: dict[str, _HostGate] = {}
        self._block = _Block(clock)

    async def search(
        self, spec: SearchSpec, *, since_ms: int | None, offset: int = 0
    ) -> SearchPage:
        """One page (30 rows) of a search, newest first, optionally only listings placed
        after `since_ms` (epoch milliseconds).

        Raises the error types in `errors.py`; the engine decides what each one means for
        the schedule. A search Marktplaats refuses (400, or 204 for one without words or a
        category) raises `InvalidSearchError`, which is permanent.
        """
        site = spec.site
        params = urls.search_params(spec, since_ms=since_ms, offset=offset)
        response = await self._send("GET", urls.search_endpoint(site), site, params=params)
        return self._read_page(response, site)

    async def listing(self, site: SiteKey, item_id: str) -> ListingDetail:
        """Re-read one listing: exact placement time, status, bids, views, seller details.

        A listing that is gone (404: sold and removed, or deleted) comes back with status
        "gone" rather than an error, because for a watcher that is an answer.
        """
        response = await self._send(
            "POST", urls.listing_endpoint(site, item_id), site, gone_ok=True
        )
        if response.status_code == HTTPStatus.NOT_FOUND:
            return ListingDetail(item_id=item_id, site=site, status="gone")
        return parse_listing_detail(_json_object(response, site), site, item_id)

    async def seller(self, site: SiteKey, seller_id: int) -> SellerProfile | None:
        """What Marktplaats shows about a seller: verifications, reviews, name, ad count.

        Two requests: the profile endpoint has no name, the seller's listings do. None
        when the profile is gone (404).
        """
        response = await self._send(
            "GET", urls.seller_profile_endpoint(site, seller_id), site, gone_ok=True
        )
        if response.status_code == HTTPStatus.NOT_FOUND:
            return None
        profile = _json_object(response, site)
        page = await self.search(SearchSpec(site=site, seller_ids=(seller_id,)), since_ms=None)
        first = page.listings[0] if page.listings else None
        return parse_seller_profile(profile, site, seller_id, first_row=first, total=page.total)

    async def seller_listings(self, site: SiteKey, seller_id: int) -> list[Listing]:
        """A seller's listings, newest first, up to three pages (90)."""
        spec = SearchSpec(site=site, seller_ids=(seller_id,))
        listings: list[Listing] = []
        for page_number in range(_SELLER_PAGES):
            page = await self.search(spec, since_ms=None, offset=page_number * PAGE_SIZE)
            listings += page.listings
            if len(page.listings) + page.skipped < PAGE_SIZE:
                break
        return listings

    async def facets(self, spec: SearchSpec) -> tuple[taxonomy.Facet, ...]:
        """The filters Marktplaats offers for a search, with counts, for the search editor."""
        params = urls.search_params(spec, since_ms=None)
        response = await self._send(
            "GET", urls.search_endpoint(spec.site), spec.site, params=params
        )
        return taxonomy.parse_facets(_json_object(response, spec.site))

    async def resolve_search_url(self, url: str) -> SearchSpec:
        """A pasted link read the way the site reads it, defaults included. One request.

        Short share links are expanded first. Prefer this to `urls.parse_search_url` when
        a person adds a search: the server adds filters a link does not show (car searches
        exclude lease cars), and knows slugs newer than this version's category list.
        """
        site = urls.site_of_url(url)
        if urls.is_short_link(url):
            expanded = await self._send(
                "GET", url.split("#", maxsplit=1)[0], site, follow_redirects=True, accept="page"
            )
            url = expanded.url + (f"#{url.split('#', 1)[1]}" if "#" in url else "")
        urls.check_search_link(url)
        page_url = url.split("#", maxsplit=1)[0]
        # Followed: the site redirects to its canonical form (filter order, seller name).
        response = await self._send(
            "GET", page_url, site, gone_ok=True, follow_redirects=True, accept="page"
        )
        if response.status_code == HTTPStatus.NOT_FOUND:
            raise InvalidSearchError(
                "Marktplaats does not know this page; check the link.", reason="not_a_search"
            )
        return urls.spec_from_page(url, response.text)

    async def diagnose(self, site: SiteKey) -> Diagnosis:
        """Check whether this computer can search Marktplaats, and say so plainly.

        Never raises for anything Marktplaats or the network does: the point is to turn
        those failures into a sentence the dashboard can show.
        """
        started = time.monotonic()
        name = _SITE_NAMES[site]
        spec = SearchSpec(site=site, l1_category_id=_DIAGNOSIS_L1)
        since_ms = int(time.time() * 1000) - _DIAGNOSIS_WINDOW_MS

        def finish(**fields: Any) -> Diagnosis:
            return Diagnosis(
                site=site, elapsed_ms=int((time.monotonic() - started) * 1000), **fields
            )

        try:
            await self.search(spec, since_ms=since_ms)
        except MarketError as exc:
            problem, message = _failure(name, exc)
            return finish(
                reachable=exc.status_code is not None,
                search_ok=False,
                http_status=exc.status_code,
                problem=problem,
                message=message,
            )
        return finish(
            reachable=True,
            search_ok=True,
            http_status=HTTPStatus.OK,
            message=f"{name} is reachable from this computer and searches work.",
        )

    async def _send(
        self,
        method: Method,
        url: str,
        site: SiteKey,
        *,
        params: Params | None = None,
        gone_ok: bool = False,
        follow_redirects: bool = False,
        accept: str = "json",
    ) -> Response:
        """One request, paced and typed. `gone_ok` lets a 404 through as an answer."""
        host = url.split("/")[2]
        gate = self._gates.get(host)
        if gate is None:
            gate = self._gates[host] = _HostGate(self._per_s, self._clock)
        if (left := self._block.left()) > 0:
            # Still inside a refusal's cooldown: asking now would only extend it.
            raise BlockedError(
                f"Marktplaats is paused for {left:.0f}s after a refusal", retry_after=left
            )
        await gate.wait_turn()

        if accept == "page":
            headers = hdr.page_headers(site)
        elif method == "POST":
            headers = hdr.app_headers(site)
        else:
            headers = hdr.json_headers(site)
        try:
            response = await self._transport.request(
                method, url, headers=headers, params=params, follow_redirects=follow_redirects
            )
        except TransportError as exc:
            raise NetworkError(str(exc)) from exc

        status = response.status_code
        if status == HTTPStatus.FORBIDDEN:
            wait = self._block.refused(None)
            log.warning(
                "marktplaats.blocked", host=host, pause_s=wait, refusals=self._block.refusals
            )
            raise BlockedError(f"{host} refused the request (403)", retry_after=wait)
        if status == HTTPStatus.TOO_MANY_REQUESTS:
            wait = self._block.refused(_retry_after(response))
            log.warning("marktplaats.rate_limited", host=host, pause_s=wait)
            raise RateLimitedError(wait)
        self._block.answered()
        if not (gone_ok and status == HTTPStatus.NOT_FOUND):
            _raise_for_status(response, host)
        return response

    def _read_page(self, response: Response, site: SiteKey) -> SearchPage:
        if response.status_code == HTTPStatus.NO_CONTENT:
            raise InvalidSearchError(
                "Marktplaats returns nothing for a search without words or a category. "
                "Add search words or pick a category.",
                status_code=HTTPStatus.NO_CONTENT,
                reason="no_words_or_category",
            )
        payload = _json_object(response, site)
        rows = payload.get("listings")
        total = payload.get("totalResultCount")
        if not isinstance(rows, list) or not isinstance(total, int):
            raise MalformedResponseError(
                f"{_SITE_NAMES[site]} search answered without listings or a total; "
                f"keys were {sorted(payload)[:8]}"
            )
        listings: list[Listing] = []
        skipped = 0
        for row in rows:
            try:
                if not isinstance(row, dict):
                    raise ParseError(f"a row that is a {type(row).__name__}")
                listings.append(parse_listing(row, site, keep_raw=self._keep_raw))
            except ParseError as exc:
                # One unreadable row should not cost the other twenty-nine.
                skipped += 1
                log.warning("listing.unparsed", site=site, error=str(exc))
        return SearchPage(listings=tuple(listings), total=total, skipped=skipped)


def _raise_for_status(response: Response, host: str) -> None:
    """Turn an HTTP status other than 403/429 into the error that says what to do."""
    status = response.status_code
    if status in (HTTPStatus.OK, HTTPStatus.NO_CONTENT):
        return
    if status == HTTPStatus.BAD_REQUEST:
        raise InvalidSearchError(
            "Marktplaats refused this search's filters. Check them, for example a minimum "
            "price above the maximum.",
            status_code=status,
            reason="refused",
        )
    if status == HTTPStatus.NOT_FOUND:
        raise ApiChangedError(
            f"{host} answered 404 where this app expects data: Marktplaats has moved it, "
            "and the app needs an update",
            status_code=status,
        )
    if status >= HTTPStatus.INTERNAL_SERVER_ERROR:
        raise NetworkError(f"{host} returned {status}", status_code=status)
    raise NetworkError(f"{host} returned an unexpected {status}", status_code=status)


def _retry_after(response: Response) -> float | None:
    raw = response.headers.get("retry-after")
    try:
        return float(raw) if raw is not None else None
    except ValueError:
        return None


def _json_object(response: Response, site: SiteKey) -> dict[str, Any]:
    """The body as a JSON object, refusing anything else."""
    try:
        payload: Any = response.json()
    except ValueError as exc:
        # Most often a firewall challenge page served with a 200.
        preview = response.text[:200].replace("\n", " ")
        raise MalformedResponseError(
            f"{_SITE_NAMES[site]} did not return JSON: {preview!r}"
        ) from exc
    if not isinstance(payload, dict):
        raise MalformedResponseError(
            f"{_SITE_NAMES[site]} returned {type(payload).__name__}, expected an object"
        )
    return payload


def _failure(name: str, exc: MarketError) -> tuple[DiagnosisProblem, str]:
    """The problem code and the sentence for a diagnosis search that failed."""
    if isinstance(exc, BlockedError):
        return "blocked", (
            f"{name} is refusing requests from this computer for now (its firewall answered "
            "403). This usually lifts within minutes; checking less often helps."
        )
    if isinstance(exc, RateLimitedError):
        return "rate_limited", (
            f"{name} says too many requests came from this address. Wait a few minutes; "
            "checking searches less often helps."
        )
    if isinstance(exc, MalformedResponseError):
        return "api_changed", (
            f"{name} no longer answers searches the way this app reads them. Marktplaats "
            "has changed its site; update the app to the latest version."
        )
    if isinstance(exc, NetworkError) and exc.status_code is None:
        return "offline", (
            f"This computer could not reach {name}. Check the internet connection, and "
            "any proxy set in the app's settings."
        )
    return "unexpected", (
        f"{name} answered the search with something unexpected ({exc}). If this keeps "
        "happening, update the app."
    )
