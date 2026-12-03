"""Reading recorded Marktplaats responses (December 2026) into the app's models."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from marktplaats_monitor.marktplaats.models import ParseError, SiteKey
from marktplaats_monitor.marktplaats.parse import (
    html_to_text,
    looks_wanted,
    parse_listing,
    parse_listing_detail,
    parse_seller_profile,
)

FIXTURES = Path(__file__).parent.parent / "fixtures" / "marktplaats"


def body(name: str) -> Any:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))["body"]


def rows(name: str) -> list[dict[str, Any]]:
    listings: list[dict[str, Any]] = body(name)["listings"]
    return listings


def top_row(name: str) -> dict[str, Any]:
    """The sponsored row: on an unwindowed search these are Admarkt (business) ads."""
    top: dict[str, Any] = body(name)["topBlock"][0]
    return top


def row(name: str, item_id: str) -> dict[str, Any]:
    return next(r for r in rows(name) if r["itemId"] == item_id)


@pytest.mark.parametrize(
    ("name", "site"),
    [
        ("search_nl", "nl"),
        ("search_nl_since", "nl"),
        ("search_nl_postcode", "nl"),
        ("search_be_nl", "be-nl"),
        ("search_be_nl_since", "be-nl"),
        ("search_be_fr", "be-fr"),
        ("search_be_fr_since", "be-fr"),
        ("search_seller", "nl"),
    ],
)
def test_every_recorded_row_parses_with_its_essentials(name: str, site: SiteKey) -> None:
    listings = [parse_listing(r, site) for r in rows(name)]
    assert all(
        listing.title and listing.url.startswith("https://") and listing.price_type != "UNKNOWN"
        for listing in listings
    )


def test_a_private_row_in_full() -> None:
    listing = parse_listing(row("search_nl_since", "m2472874605"), "nl")
    assert listing.model_dump(
        include={
            "item_id",
            "url",
            "price_cents",
            "price_type",
            "city",
            "country_code",
            "seller_id",
            "seller_business",
            "condition",
            "delivery",
        }
    ) == {
        "item_id": "m2472874605",
        "url": "https://www.marktplaats.nl/v/fietsen-en-brommers/fietsen-dames-damesfietsen/"
        "m2472874605-gazelle-grenoble-c7-elektrische-fiets-zo-goed-als-nieuw",
        "price_cents": 240000,
        "price_type": "MIN_BID",
        "city": listing.city,
        "country_code": "NL",
        "seller_id": 55607488,
        "seller_business": False,
        "condition": "Zo goed als nieuw",
        "delivery": "Ophalen of Verzenden",
    }


def test_photos_are_asked_for_at_the_phone_size() -> None:
    listing = parse_listing(rows("search_nl_since")[0], "nl")
    assert listing.photo_urls and all("$_85." in url for url in listing.photo_urls)


def test_admarkt_photos_on_their_own_cdn_are_sized_too() -> None:
    photos = parse_listing(top_row("search_nl"), "nl").photo_urls
    assert photos and all("admarkt" in url and "eps_85." in url for url in photos)


def test_photos_fall_back_to_image_urls() -> None:
    raw = dict(rows("search_nl_since")[0], pictures=[])
    photos = parse_listing(raw, "nl").photo_urls
    assert photos[0].startswith("https://") and "$_85." in photos[0]


def test_belgian_rows_carry_their_country() -> None:
    assert parse_listing(rows("search_be_fr")[0], "be-fr").country_code == "BE"


def test_distance_only_when_the_search_had_a_postcode() -> None:
    with_postcode = parse_listing(rows("search_nl_postcode")[0], "nl")
    without = parse_listing(rows("search_nl_since")[0], "nl")
    assert (with_postcode.distance_m is not None, without.distance_m) == (True, None)


@pytest.mark.parametrize(
    ("price_type", "cents", "expected"),
    [
        ("FIXED", 2500, 2500),
        ("MIN_BID", 55000, 55000),
        ("FAST_BID", 0, None),
        ("FREE", 0, 0),
        ("SEE_DESCRIPTION", 0, None),
        ("NOTK", 0, None),
        ("ON_REQUEST", 0, None),
        ("EXCHANGE", 0, None),
        ("RESERVED", 12000, 12000),
    ],
)
def test_price_types(price_type: str, cents: int, expected: int | None) -> None:
    # NOTK, ON_REQUEST, EXCHANGE and RESERVED were not in the recorded pages; the row is real
    # with its priceInfo set to what the research saw for those types.
    raw = dict(rows("search_nl_since")[0], priceInfo={"priceCents": cents, "priceType": price_type})
    listing = parse_listing(raw, "nl")
    assert (listing.price_type, listing.price_cents) == (price_type, expected)


def test_a_price_type_marktplaats_adds_later_is_unknown_not_an_error() -> None:
    raw = dict(rows("search_nl_since")[0], priceInfo={"priceCents": 100, "priceType": "AUCTION"})
    assert parse_listing(raw, "nl").price_type == "UNKNOWN"


def test_reserved_price_type_marks_the_listing_reserved() -> None:
    raw = dict(
        rows("search_nl_since")[0],
        priceInfo={"priceCents": 1, "priceType": "RESERVED"},
        reserved=False,
    )
    assert parse_listing(raw, "nl").reserved


def test_recorded_reserved_row() -> None:
    reserved = next(r for r in rows("search_nl") if r.get("reserved"))
    assert parse_listing(reserved, "nl").reserved


def test_admarkt_row_is_a_business() -> None:
    assert parse_listing(top_row("search_nl"), "nl").seller_business


def test_webshop_link_marks_a_business_even_with_a_private_id() -> None:
    raw = dict(rows("search_nl_since")[0])
    raw["sellerInformation"] = dict(raw["sellerInformation"], showWebsiteUrl=True)
    assert parse_listing(raw, "nl").seller_business


def test_business_traits_mark_a_business() -> None:
    raw = dict(rows("search_nl_since")[0], traits=["PACKAGE_FREE", "VERIFIED_SELLER"])
    assert parse_listing(raw, "nl").seller_business


def test_private_row_is_not_a_business() -> None:
    assert not parse_listing(rows("search_nl_since")[0], "nl").seller_business


def test_dagtopper_is_promoted() -> None:
    dagtopper = next(r for r in rows("search_nl") if r.get("priorityProduct") == "DAGTOPPER")
    assert parse_listing(dagtopper, "nl").promoted


def test_dagtopper_trait_alone_is_promoted() -> None:
    raw = dict(rows("search_nl_since")[0], priorityProduct="NONE", traits=["DAG_TOPPER_7DAYS"])
    assert parse_listing(raw, "nl").promoted


def test_organic_row_is_not_promoted() -> None:
    # With the offeredSince window, the recorded page has no paid rows at all.
    assert not any(parse_listing(r, "nl").promoted for r in rows("search_nl_since"))


def test_seller_sticker_is_kept() -> None:
    stickered = next(r for r in rows("search_nl") if r.get("opvalStickerText"))
    assert parse_listing(stickered, "nl").opval_sticker == stickered["opvalStickerText"]


def test_empty_sticker_is_none() -> None:
    assert (
        parse_listing(dict(rows("search_nl_since")[0], opvalStickerText=""), "nl").opval_sticker
        is None
    )


def test_wanted_ads_are_recognised_by_their_title() -> None:
    gezocht = [parse_listing(r, "nl") for r in rows("search_gezocht")]
    assert all(listing.is_wanted for listing in gezocht)


def test_an_ordinary_ad_is_not_wanted() -> None:
    assert not parse_listing(rows("search_nl_since")[0], "nl").is_wanted


@pytest.mark.parametrize(
    ("title", "wanted"),
    [
        ("Gezocht: PlayStation 5 DISC edition", True),
        ("Ik zoek een racefiets maat 56", True),
        ("Recherche vélo électrique", True),
        ("WTB iPhone 15", True),
        ("Zoekertje: fiets te koop", False),
        ("Gazelle Grenoble C7+", False),
    ],
)
def test_looks_wanted(title: str, wanted: bool) -> None:
    assert looks_wanted(title) is wanted


def test_half_an_emoji_becomes_a_replacement_character() -> None:
    # Recorded: a description cut in the middle of a surrogate pair. Left as is it would
    # crash the first UTF-8 encode (database, Telegram) far from here.
    cut = dict(row("search_nl", "m2472852419"), description="")
    description = parse_listing(cut, "nl").description or ""
    assert description.encode("utf-8").endswith("\ufffd...".encode())


def test_row_without_an_id_is_refused() -> None:
    raw = dict(rows("search_nl_since")[0])
    del raw["itemId"]
    with pytest.raises(ParseError):
        parse_listing(raw, "nl")


def test_row_without_a_title_is_refused() -> None:
    with pytest.raises(ParseError):
        parse_listing(dict(rows("search_nl_since")[0], title="  "), "nl")


def test_row_with_broken_optional_fields_still_parses() -> None:
    raw = dict(
        rows("search_nl_since")[0],
        location="Amsterdam",
        sellerInformation=None,
        pictures="none",
        imageUrls=None,
        attributes=[{"key": 5}],
        priceInfo={"priceCents": "abc"},
    )
    listing = parse_listing(raw, "nl")
    assert (listing.city, listing.seller_id, listing.photo_urls, listing.price_cents) == (
        None,
        None,
        (),
        None,
    )


def test_raw_row_is_kept_only_when_asked() -> None:
    raw = rows("search_nl_since")[0]
    assert (parse_listing(raw, "nl").raw, parse_listing(raw, "nl", keep_raw=True).raw) == (
        None,
        raw,
    )


def test_listing_detail_in_full() -> None:
    detail = parse_listing_detail(body("vip_nl"), "nl", "m2472874605")
    assert detail.model_dump(
        exclude={"description", "photo_urls", "attributes", "view_count", "favorite_count"}
    ) == {
        "item_id": "m2472874605",
        "site": "nl",
        "title": detail.title,
        "price_cents": 240000,
        "price_type": "MIN_BID",
        "status": "active",
        "posted_at": datetime(2026, 12, 2, 23, 51, 21, tzinfo=UTC),
        "bid_count": 0,
        "highest_bid_cents": None,
        "shippable": True,
        "buyer_protection": True,
        "seller_id": 55607488,
        "seller_name": "Makfiets",
        "seller_business": True,
        "seller_since": datetime(2025, 1, 19, 7, 35, 11, tzinfo=UTC),
        "seller_listing_count": 4,
        "seller_verified": False,
    }


def test_listing_detail_description_is_plain_text() -> None:
    detail = parse_listing_detail(body("vip_be_fr"), "be-fr", "m2472874663")
    assert (
        detail.description and "<" not in detail.description and "&amp;" not in detail.description
    )


def test_listing_detail_photos_at_the_phone_size() -> None:
    detail = parse_listing_detail(body("vip_nl"), "nl", "m2472874605")
    assert detail.photo_urls and all("$_85." in url for url in detail.photo_urls)


def test_listing_detail_attributes_in_the_listings_language() -> None:
    detail = parse_listing_detail(body("vip_be_fr"), "be-fr", "m2472874663")
    assert detail.attributes["condition"] == "Utilisé"


def test_listing_detail_bids() -> None:
    detail = parse_listing_detail(body("vip_bids"), "nl", "m2472846477")
    assert (detail.bid_count, detail.highest_bid_cents) == (1, 20000)


def test_admarkt_listing_detail_is_a_business() -> None:
    detail = parse_listing_detail(body("vip_nl_admarkt"), "nl", "a1533245711")
    assert detail.seller_business


def test_reserved_flag_makes_the_listing_reserved() -> None:
    payload = body("vip_nl")
    payload["flags"]["reserved"] = True
    assert parse_listing_detail(payload, "nl", "m2472874605").status == "reserved"


def test_an_ad_status_other_than_active_is_gone() -> None:
    payload = body("vip_nl")
    payload["metaData"]["adStatus"] = "CLOSED"
    assert parse_listing_detail(payload, "nl", "m2472874605").status == "gone"


def test_seller_profile_with_its_reviews_and_search_row() -> None:
    first = parse_listing(rows("search_seller")[0], "nl")
    profile = parse_seller_profile(
        body("seller_profile"), "nl", first.seller_id or 0, first_row=first, total=4
    )
    assert profile.model_dump(exclude={"site", "seller_id", "since"}) == {
        "name": first.seller_name,
        "business": first.seller_business,
        "listing_count": 4,
        "bank_account_verified": True,
        "phone_verified": True,
        "identity_verified": True,
        "review_count": 3,
        "rating": 3.7,
    }


def test_seller_profile_without_listings_or_reviews() -> None:
    profile = parse_seller_profile(
        {"bankAccount": False, "reviews": []}, "nl", 1, first_row=None, total=0
    )
    assert (profile.name, profile.review_count, profile.rating) == (None, None, None)


def test_html_to_text_keeps_paragraphs() -> None:
    html = "<p><strong>Fiets</strong>&nbsp;te koop</p><p>Zo goed als nieuw<br/>Ophalen</p>"
    assert html_to_text(html) == "Fiets te koop\n\nZo goed als nieuw\nOphalen"
