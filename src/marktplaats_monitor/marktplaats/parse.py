"""Reading Marktplaats' JSON into `Listing`, `ListingDetail` and `SellerProfile`.

Everything here is forgiving about anything but an id: Marktplaats reshapes fields without
warning, and a missing city should cost the city line, not the alert. A row that cannot
be read at all raises `ParseError`, and the caller skips that row, never the page.

Shapes measured in December 2026 on all three sites; see the recorded responses in
`tests/fixtures/marktplaats/`.
"""

from __future__ import annotations

import re
from datetime import datetime
from html import unescape
from html.parser import HTMLParser
from typing import Any, Final, cast, get_args

from marktplaats_monitor.marktplaats import urls
from marktplaats_monitor.marktplaats.models import (
    Listing,
    ListingDetail,
    ListingStatus,
    ParseError,
    PriceType,
    SellerProfile,
    SiteKey,
)

_PRICE_TYPES: Final = frozenset(get_args(PriceType))

# The ~48 KB size: sharp on a phone, light enough for an alert. Photo URLs carry their size
# in the `rule` parameter: "ecg_mp_eps$_85" for private ads, "eps_85" on the Admarkt CDN,
# with `#` as the site's own placeholder for it.
_PHOTO_SIZE: Final = "85"
_SIZE_IN_URL: Final = re.compile(r"(?<=eps)(\$?_)(\d+|#)")

# Traits only business (Admarkt) ads carry. A private seller's row never has these.
_BUSINESS_TRAITS: Final = frozenset(
    {
        "ADMARKT_CONSOLE",
        "SHOPPING_CART",
        "VERIFIED_SELLER",
        "SELLER_PROFILE_URL",
        "CUSTOMER_SUPPORT_BUSINESS_LINE",
    }
)

# Search rows say where an ad is in words; only Belgian rows carry the abbreviation.
_COUNTRY_CODES: Final = {
    "Nederland": "NL",
    "België": "BE",
    "Belgique": "BE",
    "Duitsland": "DE",
    "Allemagne": "DE",
    "Frankrijk": "FR",
    "France": "FR",
    "Luxemburg": "LU",
    "Luxembourg": "LU",
}

# "Gezocht: PlayStation 5", "Ik zoek een racefiets", "Recherche vélo", "WTB iPhone".
# Marktplaats has no field for wanted ads, so the title's wording is all there is.
_WANTED: Final = re.compile(
    r"\b(gezocht|gevraagd|ik zoek|wij zoeken|we zoeken|op zoek naar|"
    r"je cherche|recherche|cherchons|wanted|wtb)\b",
    re.IGNORECASE,
)

# Statuses the app's listing endpoint reports for an ad that can still be bought.
_LIVE_STATUSES: Final = frozenset({"ACTIVE"})


def looks_wanted(title: str) -> bool:
    """Whether a title reads as someone looking to buy rather than to sell.

    A heuristic, and labelled as one: "Schilder gezocht" (a job) matches too, which is
    what someone hiding wanted ads wants anyway.
    """
    return _WANTED.search(title) is not None


def parse_listing(row: dict[str, Any], site: SiteKey, *, keep_raw: bool = False) -> Listing:
    """One search response row (`listings[]`) as a `Listing`.

    Raises `ParseError` only when the row has no id or title; everything else degrades to
    None or a default.
    """
    item_id = row.get("itemId")
    title = _text(row.get("title"))
    if not isinstance(item_id, str) or not item_id:
        raise ParseError(f"row without an itemId: keys {sorted(row)[:8]}")
    if title is None:
        raise ParseError(f"row {item_id} has no title")

    price_info = _dict(row.get("priceInfo"))
    price_type = _price_type(price_info.get("priceType"))
    seller = _dict(row.get("sellerInformation"))
    location = _dict(row.get("location"))
    traits = tuple(t for t in row.get("traits") or () if isinstance(t, str))
    attributes = _row_attributes(row)
    vip_url = row.get("vipUrl")
    sticker = _text(row.get("opvalStickerText"))

    return Listing(
        item_id=item_id,
        site=site,
        title=title,
        url=urls.site_root(site) + vip_url
        if isinstance(vip_url, str) and vip_url.startswith("/")
        else urls.listing_url(site, item_id),
        description=_text(row.get("description")) or _text(row.get("categorySpecificDescription")),
        price_cents=_price_cents(price_info.get("priceCents"), price_type),
        price_type=price_type,
        l1_category_id=_int(row.get("l1CategoryId")),
        category_id=_int(row.get("categoryId")),
        city=_text(location.get("cityName")),
        country_code=_text(location.get("countryAbbreviation"))
        or _COUNTRY_CODES.get(str(location.get("countryName"))),
        distance_m=_distance(location.get("distanceMeters")),
        latitude=_float(location.get("latitude")),
        longitude=_float(location.get("longitude")),
        date_label=_text(row.get("date")),
        seller_id=_int(seller.get("sellerId")),
        seller_name=_text(seller.get("sellerName")),
        seller_verified=seller.get("isVerified") is True,
        seller_business=item_id.startswith("a")
        or seller.get("showWebsiteUrl") is True
        or bool(seller.get("sellerWebsiteUrl"))
        or not _BUSINESS_TRAITS.isdisjoint(traits),
        photo_urls=_row_photos(row),
        attributes=attributes,
        condition=attributes.get("condition"),
        delivery=attributes.get("delivery"),
        promoted=row.get("priorityProduct") not in (None, "NONE")
        or any(t.startswith("DAG_TOPPER") for t in traits),
        reserved=row.get("reserved") is True or price_type == "RESERVED",
        traits=traits,
        opval_sticker=sticker,
        is_wanted=looks_wanted(title),
        raw=row if keep_raw else None,
    )


def parse_listing_detail(payload: dict[str, Any], site: SiteKey, item_id: str) -> ListingDetail:
    """The app's listing endpoint (`POST app/vip/v4/item/{id}`) as a `ListingDetail`."""
    core = _dict(payload.get("adCore"))
    meta = _dict(payload.get("metaData"))
    flags = _dict(payload.get("flags"))
    seller = _dict(payload.get("sellerInformation"))
    price = _dict(core.get("price"))
    price_type = _price_type(price.get("priceType"))
    bids = [_dict(b) for b in payload.get("bids") or () if isinstance(b, dict)]
    bid_values = [v for v in (_int(b.get("value")) for b in bids) if v is not None]

    return ListingDetail(
        item_id=item_id,
        site=site,
        title=_text(core.get("title")),
        description=html_to_text(core["description"])
        if isinstance(core.get("description"), str)
        else None,
        price_cents=_price_cents(price.get("priceAmount"), price_type),
        price_type=price_type,
        status=_status(meta.get("adStatus"), reserved=flags.get("reserved") is True),
        posted_at=_datetime(meta.get("startDateTime")),
        view_count=_int(meta.get("viewAdCount")),
        favorite_count=_int(meta.get("adFavoritedCount")),
        bid_count=len(bids),
        highest_bid_cents=max(bid_values) if bid_values else None,
        photo_urls=tuple(
            _sized(url)
            for picture in core.get("pictures") or ()
            if isinstance(picture, dict)
            and isinstance(url := picture.get("extraExtraLarge") or picture.get("large"), str)
        ),
        attributes=_detail_attributes(core.get("attributes")),
        shippable=_bool(flags.get("shippable")),
        buyer_protection=_bool(core.get("buyersProtectionAllowed")),
        seller_id=_int(seller.get("id")),
        seller_name=_text(seller.get("name")),
        seller_business=_detail_business(item_id, seller.get("type")),
        seller_since=_datetime(_dict(seller.get("activeSince")).get("timestamp")),
        seller_listing_count=_int(seller.get("totalAmountOfListings")),
        seller_verified=_bool(seller.get("is_verified")),
    )


def parse_seller_profile(
    payload: dict[str, Any], site: SiteKey, seller_id: int, *, first_row: Listing | None, total: int
) -> SellerProfile:
    """The seller-profile endpoint, completed with what the seller's own search shows.

    The profile endpoint has the verification flags and reviews but no name; the
    seller's listings search (`first_row`, `total`) supplies the name, the listing count
    and whether this is a business.
    """
    reviews = [_dict(r) for r in payload.get("reviews") or () if isinstance(r, dict)]
    review = reviews[0] if reviews else {}
    return SellerProfile(
        seller_id=seller_id,
        site=site,
        name=first_row.seller_name if first_row else None,
        business=first_row.seller_business if first_row else False,
        listing_count=total,
        bank_account_verified=_bool(payload.get("bankAccount")),
        phone_verified=_bool(payload.get("phoneNumber")),
        identity_verified=_bool(payload.get("identification")),
        review_count=_int(review.get("numberOfReviews")),
        rating=_float(review.get("rating")),
    )


class _TextExtractor(HTMLParser):
    """Collects the text of a listing description, with line breaks where the HTML had them."""

    _BREAKS: Final = frozenset({"br", "p", "div", "li", "ul", "ol", "h1", "h2", "h3", "tr"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del attrs
        if tag in self._BREAKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        # <br/> arrives as a start and an end tag: one line break, not two.
        if tag in self._BREAKS and tag != "br":
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def html_to_text(html: str) -> str:
    """A listing description as plain text: tags gone, entities decoded, paragraphs kept."""
    extractor = _TextExtractor()
    extractor.feed(html)
    extractor.close()
    text = unescape("".join(extractor.parts)).replace("\xa0", " ")
    lines = [" ".join(line.split()) for line in text.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _text(value: Any) -> str | None:
    """A stripped string, or None for anything empty or not a string.

    Marktplaats sometimes cuts a description in the middle of an emoji, leaving half a
    surrogate pair that Python reads fine but cannot encode: it would crash the database
    write or the Telegram send much later. It becomes U+FFFD here instead.
    """
    if not isinstance(value, str):
        return None
    cleaned = value.encode("utf-8", "surrogatepass").decode("utf-8", "replace").strip()
    return cleaned or None


def _dict(value: Any) -> dict[str, Any]:
    return cast("dict[str, Any]", value) if isinstance(value, dict) else {}


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value)
    return None


def _float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _datetime(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo else None


def _price_type(value: Any) -> PriceType:
    return cast("PriceType", value) if value in _PRICE_TYPES else "UNKNOWN"


def _price_cents(value: Any, price_type: PriceType) -> int | None:
    """An amount only where there is one: "Bieden" and "Zie omschrijving" send 0."""
    cents = _int(value)
    if cents is not None and cents > 0:
        return cents
    return 0 if price_type == "FREE" else None


def _distance(value: Any) -> int | None:
    # -1000 is Marktplaats' "the search had no postcode".
    distance = _int(value)
    return distance if distance is not None and distance >= 0 else None


def _detail_business(item_id: str, seller_type: Any) -> bool | None:
    if item_id.startswith("a") or seller_type == "TRADER":
        return True
    return False if seller_type == "CONSUMER" else None


def _status(ad_status: Any, *, reserved: bool) -> ListingStatus:
    if ad_status is not None and ad_status not in _LIVE_STATUSES:
        return "gone"
    return "reserved" if reserved else "active"


def _sized(url: str) -> str:
    absolute = f"https:{url}" if url.startswith("//") else url
    return _SIZE_IN_URL.sub(rf"\g<1>{_PHOTO_SIZE}", absolute, count=1)


def _row_photos(row: dict[str, Any]) -> tuple[str, ...]:
    """Every photo of a row, cover first, at the alert size."""
    photos: list[str] = []
    for picture in row.get("pictures") or ():
        if not isinstance(picture, dict):
            continue
        url = picture.get("extraExtraLargeUrl") or picture.get("url")
        if isinstance(url, str) and url:
            photos.append(_sized(url))
    if not photos:
        photos = [_sized(u) for u in row.get("imageUrls") or () if isinstance(u, str) and u]
    return tuple(photos)


def _row_attributes(row: dict[str, Any]) -> dict[str, str]:
    """`attributes` and `extendedAttributes` merged, multi-valued ones joined with commas."""
    merged: dict[str, str] = {}
    for source in (row.get("extendedAttributes"), row.get("attributes")):
        for attribute in source or ():
            if not isinstance(attribute, dict) or not isinstance(attribute.get("key"), str):
                continue
            values = [v for v in attribute.get("values") or () if isinstance(v, str) and v]
            value = ", ".join(values) or _text(attribute.get("value"))
            if value:
                merged[attribute["key"]] = value
    return merged


def _detail_attributes(raw: Any) -> dict[str, str]:
    attributes: dict[str, str] = {}
    for attribute in raw or ():
        if not isinstance(attribute, dict) or not isinstance(attribute.get("key"), str):
            continue
        names = [
            name
            for value in attribute.get("values") or ()
            if isinstance(value, dict) and (name := _text(value.get("name")))
        ]
        if names:
            attributes[attribute["key"]] = ", ".join(names)
    return attributes
