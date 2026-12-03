"""Marktplaats URLs: reading a search link a person pasted, and building API requests.

A search page's address maps one to one onto the search API's parameters. The grammar
below was recovered from the site's own JavaScript (its hash parser and API serializer)
and checked against what the server itself resolves, in December 2026:

    path   /q/<words>/                     query ('+' and '-' are spaces)
           /l/<l1-slug>/[<l2-slug>/]       category, by slug (see `taxonomy`)
           /cp/<l1-id>/<slug>/             a category's landing page
           /f/<slug+slug>/<id+id>/         attribute filters: the ids are in the URL
           /p/<n>/                         page n: ignored, a monitor reads page one
           /u/<name>/<seller-id>/          one seller's listings
    hash   #k:v|k:v  (decoded once, split on '|', then on the first ':')
           q              query (wins over the path's)
           f              comma-separated attribute ids
           <Key>From/To   a range, for any key in `RANGE_KEYS` (prices in cents)
           Language       comma-separated, Belgian sites
           ta             text attributes: key=v1,v2~key2=v
           postcode, distanceMeters
           offeredSince, sortBy, sortOrder: ignored, the monitor always asks for the
                          newest first and sets its own time window

The server adds a few defaults the URL does not show (car searches get "not lease",
attribute 10882). `spec_from_page` picks those up from the page itself; the client's
`resolve_search_url` fetches it.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Final
from urllib.parse import quote, unquote, unquote_plus, urlsplit

from pydantic import BaseModel, ConfigDict

from marktplaats_monitor.marktplaats import taxonomy
from marktplaats_monitor.marktplaats.errors import InvalidSearchError
from marktplaats_monitor.marktplaats.models import SiteKey

# Marktplaats returns at most 30 rows per page whenever results are sorted, whatever limit
# is asked for, and floors the offset to a multiple of the limit. So pages are 30 rows.
PAGE_SIZE: Final = 30

_HOSTS: Final[dict[SiteKey, str]] = {
    "nl": "www.marktplaats.nl",
    "be-nl": "www.2dehands.be",
    "be-fr": "www.2ememain.be",
}
# The app's listing endpoint: one host per index. 2ememain is 2dehands in French.
_APP_HOSTS: Final[dict[SiteKey, str]] = {
    "nl": "app.marktplaats.nl",
    "be-nl": "app.2dehands.be",
    "be-fr": "app.2dehands.be",
}
# Share links: these open the listing in the app when it is installed, the site otherwise.
_LINK_HOSTS: Final[dict[SiteKey, str]] = {
    "nl": "link.marktplaats.nl",
    "be-nl": "link.2dehands.be",
    "be-fr": "link.2ememain.be",
}
_DOMAINS: Final[dict[str, SiteKey]] = {
    "marktplaats.nl": "nl",
    "2dehands.be": "be-nl",
    "2ememain.be": "be-fr",
}

# Every key the site's bundle serialises as `attributeRanges[]=<Key>:<from>:<to>`.
RANGE_KEYS: Final = frozenset(
    {
        "PriceCents",
        "mileage",
        "constructionYear",
        "numberOfSeats",
        "numberOfSeatsBE",
        "engineHorsepower",
        "enginePowerKW",
        "engineDisplacement",
        "numberOfCilindersCars",
        "batteryCapacity",
        "batteryChargeTime",
        "batteryFastChargeTime",
        "range",
        "towingWeightBrakes",
        "towingWeightNoBrakes",
        "roadTax",
        "emptyWeightCars",
    }
)

_ITEM_ID: Final = re.compile(r"^[am]\d{6,}$")
_VIP_SEGMENT: Final = re.compile(r"^([am]\d{6,})(-|$)")
_RANGE_HASH_KEY: Final = re.compile(r"^(.+)(From|To)$")
# Hash keys the monitor deliberately ignores: it sets its own sort and time window.
_IGNORED_HASH_KEYS: Final = frozenset(
    {"offeredSince", "sortBy", "sortOrder", "sortAttribute", "limit", "asSavedSearch", "p"}
)
_PATH_MARKERS: Final = frozenset({"q", "l", "f", "p", "u", "h", "cp"})


class SearchSpec(BaseModel):
    """Everything that defines one search on one site, independent of how it was entered.

    Lists are kept sorted, so the same search entered twice compares equal and is
    fetched once per check.
    """

    model_config = ConfigDict(frozen=True)

    site: SiteKey = "nl"
    query: str | None = None
    l1_category_id: int | None = None
    l2_category_ids: tuple[int, ...] = ()
    attributes_by_id: tuple[int, ...] = ()
    # "key:value" pairs, e.g. "Language:all-languages". Never offeredSince: the client adds it.
    attributes_by_key: tuple[str, ...] = ()
    # "Key:from:to" with "null" for an open end, e.g. "PriceCents:null:5000".
    ranges: tuple[str, ...] = ()
    postcode: str | None = None
    distance_m: int | None = None
    seller_ids: tuple[int, ...] = ()


@dataclass
class _Draft:
    """A search being read from a URL, before its slugs are turned into ids."""

    site: SiteKey
    query: str | None = None
    l1_id: int | None = None
    l1_slug: str | None = None
    l2_slug: str | None = None
    l2_ids: list[int] = field(default_factory=list)
    ids: list[int] = field(default_factory=list)
    by_key: list[str] = field(default_factory=list)
    ranges: dict[str, list[str | None]] = field(default_factory=dict)
    postcode: str | None = None
    distance_m: int | None = None
    seller_ids: list[int] = field(default_factory=list)
    region: str | None = None


def site_root(site: SiteKey) -> str:
    return f"https://{_HOSTS[site]}"


def search_endpoint(site: SiteKey) -> str:
    return f"{site_root(site)}/lrp/api/search"


def listing_endpoint(site: SiteKey, item_id: str) -> str:
    return f"https://{_APP_HOSTS[site]}/app/vip/v4/item/{item_id}"


def seller_profile_endpoint(site: SiteKey, seller_id: int) -> str:
    return f"{site_root(site)}/v/api/seller-profile/{seller_id}"


def listing_url(site: SiteKey, item_id: str) -> str:
    """A listing's page. The site redirects the bare id to the full /v/... address."""
    return f"{site_root(site)}/{item_id}"


def app_listing_url(site: SiteKey, item_id: str) -> str:
    """The share link: opens the listing in the Marktplaats or 2dehands app if installed."""
    return f"https://{_LINK_HOSTS[site]}/{item_id}"


def site_of_url(url: str) -> SiteKey:
    """Which site a link belongs to. Raises `InvalidSearchError` for any other address."""
    host = (urlsplit(_with_scheme(url)).hostname or "").lower()
    for domain, site in _DOMAINS.items():
        if host == domain or host.endswith("." + domain):
            return site
    raise InvalidSearchError(
        "This is not a Marktplaats, 2dehands or 2ememain link.", reason="not_marktplaats"
    )


def is_short_link(url: str) -> bool:
    """A link.marktplaats.nl-style share link, which only the site can expand."""
    return (urlsplit(_with_scheme(url)).hostname or "").lower().startswith("link.")


def listing_id_of_url(url: str) -> str | None:
    """The listing id in a link to one listing (page, bare id or share link), else None."""
    segments = [s for s in urlsplit(_with_scheme(url)).path.split("/") if s]
    if not segments:
        return None
    if segments[0] == "v" and len(segments) >= 2:  # noqa: PLR2004
        match = _VIP_SEGMENT.match(segments[-1])
        return match.group(1) if match else None
    return segments[0] if len(segments) == 1 and _ITEM_ID.match(segments[0]) else None


def parse_search_url(url: str) -> SearchSpec:
    """A pasted search link as a `SearchSpec`, offline.

    Raises `InvalidSearchError`, with a sentence a person can act on and a `reason`
    code the interface can translate, for anything that is not a search: a link to one
    listing, another website, a category slug this version does not know.
    """
    draft = _read(url)
    if draft.region is not None:
        raise InvalidSearchError(
            "Region links (/h/...) cannot be read without asking Marktplaats; "
            "use a postcode and distance instead.",
            reason="needs_online",
        )
    _resolve_slugs(draft, strict=True)
    return _finish(draft)


def check_search_link(url: str) -> None:
    """Raise `InvalidSearchError` now for a link that cannot be a search, before any request."""
    _read(url)


def spec_from_page(url: str, html: str) -> SearchSpec:
    """A search link read together with the page the site serves for it.

    The page's `__NEXT_DATA__` holds the search the server resolved from the path,
    including defaults the URL never shows (cars: not lease). The hash part of the URL is
    never sent to the server, so it is read from the URL and applied on top, as the
    site's own JavaScript does.

    Pages that carry no search of their own are read from the link alone.
    """
    draft = _read(url)
    request = _server_request(html)
    if request is None:
        # A page without a search of its own, such as a category's landing page (/cp/):
        # the link itself says everything there is.
        return parse_search_url(url)
    server = _draft_from_request(draft.site, request)
    # Slugs the vendored tree does not know are fine here: the server resolved them.
    _resolve_slugs(draft, strict=False)
    merged = _Draft(
        site=draft.site,
        query=server.query or draft.query,
        l1_id=server.l1_id or draft.l1_id,
        l2_ids=server.l2_ids or draft.l2_ids,
        ids=[*server.ids, *draft.ids],
        by_key=[*server.by_key, *draft.by_key],
        ranges={**server.ranges, **draft.ranges},
        postcode=draft.postcode or server.postcode,
        distance_m=draft.distance_m or server.distance_m,
        seller_ids=draft.seller_ids,
    )
    return _finish(merged)


def search_params(
    spec: SearchSpec, *, since_ms: int | None, offset: int = 0
) -> list[tuple[str, str]]:
    """The `/lrp/api/search` parameters for one page of a search, newest first.

    `since_ms` (epoch milliseconds) limits results to listings placed after it. This is
    what keeps paid "dagtoppers" from filling every page: with a date sort they are
    dated days ahead and would otherwise sit on top of every page.
    """
    params: list[tuple[str, str]] = []
    if spec.query:
        params += [("query", spec.query), ("searchInTitleAndDescription", "true")]
    if spec.l1_category_id is not None:
        params.append(("l1CategoryId", str(spec.l1_category_id)))
    # Plural with brackets: the singular `l2CategoryId` is silently ignored.
    params += [("l2CategoryIds[]", str(i)) for i in spec.l2_category_ids]
    params += [("attributesById[]", str(i)) for i in spec.attributes_by_id]
    params += [("attributesByKey[]", pair) for pair in spec.attributes_by_key]
    if since_ms is not None:
        params.append(("attributesByKey[]", f"offeredSince:{since_ms}"))
    params += [("attributeRanges[]", r) for r in spec.ranges]
    # A postcode alone filters nothing; the site only sends it with a distance.
    if spec.postcode and spec.distance_m:
        params += [("postcode", spec.postcode), ("distanceMeters", str(spec.distance_m))]
    params += [("sellerIds[]", str(i)) for i in spec.seller_ids]
    params += [
        ("sortBy", "SORT_INDEX"),
        ("sortOrder", "DECREASING"),
        ("limit", str(PAGE_SIZE)),
        ("offset", str(offset)),
    ]
    return params


def search_url(spec: SearchSpec) -> str:
    """The address that opens this search on the site, newest listings first.

    Several subcategories cannot be written in a link (the path holds one), so such a
    search opens on its main category.
    """
    path = ""
    if spec.l1_category_id is not None:
        l1 = taxonomy.category(spec.site, spec.l1_category_id)
        if l1 is not None:
            path += f"/l/{l1.slug}"
            l2 = (
                taxonomy.category(spec.site, spec.l2_category_ids[0])
                if len(spec.l2_category_ids) == 1
                else None
            )
            if l2 is not None:
                path += f"/{l2.slug}"
    if spec.query:
        path += "/q/" + "+".join(quote(word, safe="") for word in spec.query.split())
    if spec.seller_ids and not path:
        # Any name works: the site redirects to the seller's own.
        path = f"/u/verkoper/{spec.seller_ids[0]}"
    return f"{site_root(spec.site)}{path}/#" + "|".join(_hash_tokens(spec))


def _hash_tokens(spec: SearchSpec) -> list[str]:
    tokens: list[str] = []
    if spec.attributes_by_id:
        tokens.append("f:" + ",".join(map(str, spec.attributes_by_id)))
    text_attributes: dict[str, list[str]] = {}
    for pair in spec.attributes_by_key:
        key, _, value = pair.partition(":")
        text_attributes.setdefault(key, []).append(value)
    if languages := text_attributes.pop("Language", None):
        tokens.append("Language:" + ",".join(languages))
    if text_attributes:
        tokens.append("ta:" + "~".join(f"{k}={','.join(v)}" for k, v in text_attributes.items()))
    for entry in spec.ranges:
        key, low, high = entry.split(":")
        if low != "null":
            tokens.append(f"{key}From:{low}")
        if high != "null":
            tokens.append(f"{key}To:{high}")
    if spec.postcode and spec.distance_m:
        tokens += [f"postcode:{spec.postcode}", f"distanceMeters:{spec.distance_m}"]
    tokens += ["sortBy:SORT_INDEX", "sortOrder:DECREASING"]
    return tokens


def _with_scheme(url: str) -> str:
    stripped = url.strip()
    return stripped if "://" in stripped else f"https://{stripped}"


def _read(url: str) -> _Draft:
    """Path and hash of a search link, slugs not yet resolved."""
    if not url.strip():
        raise InvalidSearchError("Paste a link to a search.", reason="empty")
    site = site_of_url(url)
    if is_short_link(url) or listing_id_of_url(url):
        raise InvalidSearchError(
            "This link opens one listing, not a search. Open a search on the site and "
            "copy its address instead.",
            reason="listing_link",
        )
    parts = urlsplit(_with_scheme(url))
    draft = _Draft(site=site)
    _read_path(draft, [s for s in parts.path.split("/") if s])
    if parts.fragment:
        _read_hash(draft, parts.fragment)
    return draft


def _read_path(draft: _Draft, segments: list[str]) -> None:
    i = 0
    while i < len(segments):
        marker, rest = segments[i], segments[i + 1 :]
        if marker == "q" and rest:
            draft.query = unquote_plus(rest[0]).replace("-", " ")
            i += 2
        elif marker == "l" and rest:
            draft.l1_slug = rest[0]
            i += 2
            if len(rest) > 1 and rest[1] not in _PATH_MARKERS:
                draft.l2_slug = rest[1]
                i += 1
        elif marker == "cp" and rest and rest[0].isdigit():
            draft.l1_id = int(rest[0])
            i += 3
        elif marker == "f" and len(rest) >= 2:  # noqa: PLR2004
            draft.ids += [int(x) for x in rest[1].split("+") if x.isdigit()]
            i += 3
        elif marker == "u" and len(rest) >= 2 and rest[1].isdigit():  # noqa: PLR2004
            draft.seller_ids.append(int(rest[1]))
            i += 3
        elif marker == "h" and rest:
            draft.region = rest[0]
            i += 2
        elif marker == "p":
            i += 2
        else:
            raise InvalidSearchError(
                "This link is not a search page. Open a search on the site and copy its address.",
                reason="not_a_search",
            )


def _read_hash(draft: _Draft, fragment: str) -> None:  # noqa: C901
    for token in unquote(fragment).split("|"):
        key, _, value = token.partition(":")
        value = value.split(":")[0]  # the site keeps only the first ':'-separated part
        if not key or not value or key in _IGNORED_HASH_KEYS:
            continue
        if (match := _RANGE_HASH_KEY.match(key)) and match.group(1) in RANGE_KEYS:
            _set_range(draft, match.group(1), match.group(2), value)
        elif key == "q":
            draft.query = value.replace("+", " ")
        elif key == "f":
            draft.ids += [int(x) for x in value.split(",") if x.isdigit()]
        elif key == "Language":
            draft.by_key += [f"Language:{x}" for x in value.split(",") if x]
        elif key == "ta":
            for group in value.split("~"):
                name, _, values = group.partition("=")
                draft.by_key += [f"{name}:{v}" for v in values.split(",") if name and v]
        elif key == "postcode":
            draft.postcode = value.replace(" ", "").upper()
        elif key == "distanceMeters" and value.isdigit():
            draft.distance_m = int(value)


def _set_range(draft: _Draft, key: str, end: str, value: str) -> None:
    if not value.isdigit():
        raise InvalidSearchError(
            f"The filter {key}{end} ({value}) is not a whole number.", reason="bad_range"
        )
    bounds = draft.ranges.setdefault(key, [None, None])
    bounds[0 if end == "From" else 1] = value


def _resolve_slugs(draft: _Draft, *, strict: bool) -> None:
    if draft.l1_slug is not None:
        l1 = taxonomy.l1_by_slug(draft.site, draft.l1_slug)
        if l1 is None and strict:
            raise InvalidSearchError(
                f"The category '{draft.l1_slug}' is not one this version knows.",
                reason="unknown_category",
            )
        draft.l1_id = l1.id if l1 else draft.l1_id
    if draft.l2_slug is not None and draft.l1_id is not None:
        l2 = taxonomy.l2_by_slug(draft.site, draft.l1_id, draft.l2_slug)
        if l2 is None and strict:
            raise InvalidSearchError(
                f"The subcategory '{draft.l2_slug}' is not one this version knows.",
                reason="unknown_category",
            )
        if l2 is not None:
            draft.l2_ids.append(l2.id)


def _finish(draft: _Draft) -> SearchSpec:
    """The draft as a spec, refusing what Marktplaats would refuse."""
    query = " ".join((draft.query or "").split()) or None
    if query is None and draft.l1_id is None and not draft.seller_ids:
        raise InvalidSearchError(
            "A search needs words, a category or a seller; this link has none.",
            reason="no_words_or_category",
        )
    ranges: list[str] = []
    for key, (low, high) in sorted(draft.ranges.items()):
        if low is not None and high is not None and int(low) > int(high):
            raise InvalidSearchError(
                f"The filter {key} goes from {low} to {high}: the minimum is above the maximum.",
                reason="bad_range",
            )
        ranges.append(f"{key}:{low or 'null'}:{high or 'null'}")
    return SearchSpec(
        site=draft.site,
        query=query,
        l1_category_id=draft.l1_id,
        l2_category_ids=tuple(sorted(set(draft.l2_ids))),
        attributes_by_id=tuple(sorted({i for i in draft.ids if i > 0})),
        attributes_by_key=tuple(sorted(set(draft.by_key))),
        ranges=tuple(ranges),
        postcode=draft.postcode,
        distance_m=draft.distance_m,
        seller_ids=tuple(sorted(set(draft.seller_ids))),
    )


_NEXT_DATA: Final = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL)


def _server_request(html: str) -> dict[str, Any] | None:
    match = _NEXT_DATA.search(html)
    if match is None:
        return None
    try:
        data = json.loads(match.group(1))
        request = data["props"]["pageProps"]["searchRequestAndResponse"]["searchRequest"]
    except (ValueError, KeyError, TypeError):
        return None
    original = request.get("originalRequest") if isinstance(request, dict) else None
    return original if isinstance(original, dict) else None


def _draft_from_request(site: SiteKey, request: dict[str, Any]) -> _Draft:
    """The server's resolved search (`searchRequest.originalRequest`) as a draft."""
    draft = _Draft(site=site)
    query = request.get("searchQuery")
    draft.query = query if isinstance(query, str) and query else None
    categories = request.get("categories") or {}
    l1 = categories.get("l1Category") or {}
    draft.l1_id = l1.get("id") if isinstance(l1.get("id"), int) else None
    draft.l2_ids = [
        c["id"] for c in categories.get("l2Categories") or () if isinstance(c.get("id"), int)
    ]
    draft.ids = [i for i in request.get("attributesById") or () if isinstance(i, int) and i > 0]
    draft.by_key = [
        f"{a['attributeKey']}:{a['attributeValueKey']}"
        for a in request.get("attributesByKey") or ()
        if isinstance(a, dict)
        and a.get("attributeKey") not in (None, "offeredSince")
        and a.get("attributeValueKey")
    ]
    distance = request.get("distance") or {}
    postcode = distance.get("postcode")
    draft.postcode = (
        postcode.replace(" ", "").upper() if isinstance(postcode, str) and postcode else None
    )
    meters = distance.get("distanceMeters")
    draft.distance_m = meters if isinstance(meters, int) and meters > 0 else None
    return draft
