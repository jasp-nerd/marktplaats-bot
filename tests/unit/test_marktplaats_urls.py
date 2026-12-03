from __future__ import annotations

from pathlib import Path

import pytest

from marktplaats_monitor.marktplaats.errors import InvalidSearchError
from marktplaats_monitor.marktplaats.urls import (
    SearchSpec,
    app_listing_url,
    listing_id_of_url,
    listing_url,
    parse_search_url,
    search_params,
    search_url,
    site_of_url,
    spec_from_page,
)

FIXTURES = Path(__file__).parent.parent / "fixtures" / "marktplaats"


# The verified examples from the API research (A §7): each URL, and the parameters the
# site itself sends for it.


def test_query_with_price_range_and_distance() -> None:
    spec = parse_search_url(
        "https://www.marktplaats.nl/q/iphone+15+pro/#PriceCentsFrom:30000|PriceCentsTo:70000"
        "|postcode:1012AB|distanceMeters:25000|sortBy:SORT_INDEX|sortOrder:DECREASING"
    )
    assert spec == SearchSpec(
        site="nl",
        query="iphone 15 pro",
        ranges=("PriceCents:30000:70000",),
        postcode="1012AB",
        distance_m=25000,
    )


def test_category_slugs_attribute_ids_and_hash_query() -> None:
    spec = parse_search_url(
        "https://www.marktplaats.nl/l/fietsen-en-brommers/fietsen-racefietsen/f/carbon+heren/"
        "3584+3519/#q:canyon|f:31|offeredSince:Gisteren"
    )
    assert spec == SearchSpec(
        site="nl",
        query="canyon",
        l1_category_id=445,
        l2_category_ids=(464,),
        attributes_by_id=(31, 3519, 3584),
    )


def test_cars_with_every_kind_of_range() -> None:
    spec = parse_search_url(
        "https://www.marktplaats.nl/l/auto-s/volkswagen/f/benzine/473/#q:golf"
        "|constructionYearFrom:2015|mileageTo:150000|PriceCentsTo:1500000"
    )
    assert (spec.l1_category_id, spec.l2_category_ids, spec.attributes_by_id) == (
        91,
        (157,),
        (473,),
    )
    assert spec.ranges == (
        "PriceCents:null:1500000",
        "constructionYear:2015:null",
        "mileage:null:150000",
    )


def test_category_page_with_query_in_the_path() -> None:
    spec = parse_search_url("https://www.marktplaats.nl/l/spelcomputers-en-games/q/ps5/")
    assert spec == SearchSpec(site="nl", query="ps5", l1_category_id=356)


def test_2dehands_language_filter() -> None:
    spec = parse_search_url(
        "https://www.2dehands.be/q/velo/#Language:all-languages|sortBy:SORT_INDEX"
    )
    assert spec == SearchSpec(
        site="be-nl", query="velo", attributes_by_key=("Language:all-languages",)
    )


def test_2ememain_reads_its_own_french_slugs() -> None:
    spec = parse_search_url("https://www.2ememain.be/l/velos-velomoteurs/")
    assert (spec.site, spec.l1_category_id) == ("be-fr", 445)


def test_belgian_slugs_differ_from_dutch_ones() -> None:
    assert parse_search_url("https://www.2dehands.be/l/immo/").l1_category_id == 1032


def test_category_landing_page() -> None:
    assert parse_search_url("https://www.marktplaats.nl/cp/445/fietsen-en-brommers/") == SearchSpec(
        l1_category_id=445
    )


def test_seller_page() -> None:
    spec = parse_search_url("https://www.marktplaats.nl/u/fietshuis-koen/21766959/")
    assert spec.seller_ids == (21766959,)


def test_text_attributes_become_key_value_pairs() -> None:
    spec = parse_search_url(
        "https://www.marktplaats.nl/q/jas/#ta:brand=Gazelle,Batavus~colour=rood"
    )
    assert spec.attributes_by_key == ("brand:Batavus", "brand:Gazelle", "colour:rood")


def test_page_number_is_ignored() -> None:
    assert parse_search_url("https://www.marktplaats.nl/q/fiets/p/3/") == SearchSpec(query="fiets")


def test_dashes_and_pluses_in_path_words_are_spaces() -> None:
    assert parse_search_url("https://www.marktplaats.nl/q/gazelle-tour+populair/").query == (
        "gazelle tour populair"
    )


def test_percent_encoded_hash_is_decoded_once() -> None:
    spec = parse_search_url("https://www.marktplaats.nl/q/fiets/#PriceCentsTo%3A5000%7Cf%3A31")
    assert (spec.ranges, spec.attributes_by_id) == (("PriceCents:null:5000",), (31,))


def test_link_without_scheme_or_www() -> None:
    assert parse_search_url("marktplaats.nl/q/fiets/").query == "fiets"


def test_same_search_entered_in_another_order_compares_equal() -> None:
    first = parse_search_url("https://www.marktplaats.nl/q/fiets/#f:32,31|PriceCentsTo:5000")
    second = parse_search_url("https://www.marktplaats.nl/q/fiets/#PriceCentsTo:5000|f:31,32")
    assert first == second


def test_offered_since_and_sort_in_a_link_are_left_to_the_monitor() -> None:
    spec = parse_search_url(
        "https://www.marktplaats.nl/q/fiets/#offeredSince:Gisteren|sortBy:PRICE|sortOrder:INCREASING"
    )
    assert spec == SearchSpec(query="fiets")


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("", "empty"),
        ("https://www.vinted.nl/catalog?search_text=fiets", "not_marktplaats"),
        (
            "https://www.marktplaats.nl/v/fietsen-en-brommers/damesfietsen/m2472874605-gazelle",
            "listing_link",
        ),
        ("https://www.marktplaats.nl/m2472874605", "listing_link"),
        ("https://link.marktplaats.nl/m2472874605", "listing_link"),
        ("https://www.marktplaats.nl/", "no_words_or_category"),
        ("https://www.marktplaats.nl/l/does-not-exist/", "unknown_category"),
        ("https://www.marktplaats.nl/l/fietsen-en-brommers/nope/", "unknown_category"),
        ("https://www.marktplaats.nl/q/fiets/#PriceCentsFrom:9000|PriceCentsTo:5000", "bad_range"),
        ("https://www.marktplaats.nl/q/fiets/#PriceCentsTo:veel", "bad_range"),
        ("https://www.marktplaats.nl/h/amsterdam/q/fiets/", "needs_online"),
        ("https://www.marktplaats.nl/my-account/favorites/", "not_a_search"),
    ],
)
def test_links_that_are_not_searches_are_refused_with_a_reason(url: str, reason: str) -> None:
    with pytest.raises(InvalidSearchError) as caught:
        parse_search_url(url)
    assert caught.value.reason == reason


def test_plain_words_are_not_a_link() -> None:
    # The caller builds SearchSpec(query=...) itself; guessing here would hide typos.
    with pytest.raises(InvalidSearchError):
        parse_search_url("racefiets carbon")


def test_server_defaults_are_picked_up_from_the_page() -> None:
    html = (FIXTURES / "page_cars.html").read_text(encoding="utf-8")
    spec = spec_from_page(
        "https://www.marktplaats.nl/l/auto-s/volkswagen/f/benzine/473/#q:golf|mileageTo:150000",
        html,
    )
    # 10882 ("koop", not lease) is not in the link: only the server adds it.
    assert spec == SearchSpec(
        query="golf",
        l1_category_id=91,
        l2_category_ids=(157,),
        attributes_by_id=(473, 10882),
        ranges=("mileage:null:150000",),
    )


def test_a_slug_newer_than_the_vendored_tree_is_resolved_by_the_page() -> None:
    html = (FIXTURES / "page_cars.html").read_text(encoding="utf-8")
    spec = spec_from_page("https://www.marktplaats.nl/l/auto-s/brand-new-make/", html)
    assert spec.l2_category_ids == (157,)


def test_a_page_without_a_search_is_read_from_the_link() -> None:
    html = "<html><body>category landing page</body></html>"
    spec = spec_from_page("https://www.marktplaats.nl/cp/445/fietsen-en-brommers/", html)
    assert spec.l1_category_id == 445


def test_search_params_always_ask_for_newest_first_in_pages_of_30() -> None:
    params = search_params(SearchSpec(l1_category_id=445), since_ms=None, offset=60)
    assert params[-4:] == [
        ("sortBy", "SORT_INDEX"),
        ("sortOrder", "DECREASING"),
        ("limit", "30"),
        ("offset", "60"),
    ]


def test_search_params_with_words_search_descriptions_too() -> None:
    params = search_params(SearchSpec(query="fiets"), since_ms=None)
    assert params[:2] == [("query", "fiets"), ("searchInTitleAndDescription", "true")]


def test_search_params_without_words_send_no_query() -> None:
    params = dict(search_params(SearchSpec(l1_category_id=445), since_ms=None))
    assert "query" not in params and "searchInTitleAndDescription" not in params


def test_search_params_time_window_is_an_offered_since_attribute() -> None:
    params = search_params(SearchSpec(query="fiets"), since_ms=1_796_250_000_000)
    assert ("attributesByKey[]", "offeredSince:1796250000000") in params


def test_search_params_subcategories_use_the_plural_bracketed_key() -> None:
    params = search_params(
        SearchSpec(l1_category_id=445, l2_category_ids=(464, 465)), since_ms=None
    )
    assert [p for p in params if p[0].startswith("l2")] == [
        ("l2CategoryIds[]", "464"),
        ("l2CategoryIds[]", "465"),
    ]


def test_search_params_every_filter_kind() -> None:
    spec = SearchSpec(
        query="golf",
        l1_category_id=91,
        attributes_by_id=(473, 10882),
        attributes_by_key=("Language:all-languages",),
        ranges=("PriceCents:null:1500000",),
        postcode="1012AB",
        distance_m=25000,
        seller_ids=(42,),
    )
    params = search_params(spec, since_ms=5, offset=0)
    assert params[:13] == [
        ("query", "golf"),
        ("searchInTitleAndDescription", "true"),
        ("l1CategoryId", "91"),
        ("attributesById[]", "473"),
        ("attributesById[]", "10882"),
        ("attributesByKey[]", "Language:all-languages"),
        ("attributesByKey[]", "offeredSince:5"),
        ("attributeRanges[]", "PriceCents:null:1500000"),
        ("postcode", "1012AB"),
        ("distanceMeters", "25000"),
        ("sellerIds[]", "42"),
        ("sortBy", "SORT_INDEX"),
        ("sortOrder", "DECREASING"),
    ]


def test_search_params_postcode_without_distance_is_not_sent() -> None:
    # Marktplaats ignores a postcode alone; sending it would suggest a filter that is not there.
    params = dict(search_params(SearchSpec(query="fiets", postcode="1012AB"), since_ms=None))
    assert "postcode" not in params


@pytest.mark.parametrize(
    "spec",
    [
        SearchSpec(
            query="iphone 15 pro",
            ranges=("PriceCents:30000:70000",),
            postcode="1012AB",
            distance_m=25000,
        ),
        SearchSpec(
            query="canyon", l1_category_id=445, l2_category_ids=(464,), attributes_by_id=(31,)
        ),
        SearchSpec(site="be-fr", query="velo electrique", l1_category_id=445),
        SearchSpec(
            site="be-nl", l1_category_id=1032, attributes_by_key=("Language:all-languages",)
        ),
        SearchSpec(
            query="jas", attributes_by_key=("brand:Batavus", "brand:Gazelle", "colour:rood")
        ),
        SearchSpec(seller_ids=(21766959,)),
    ],
)
def test_search_url_opens_the_same_search(spec: SearchSpec) -> None:
    assert parse_search_url(search_url(spec)) == spec


def test_search_url_sorts_newest_first() -> None:
    assert search_url(SearchSpec(query="fiets")) == (
        "https://www.marktplaats.nl/q/fiets/#sortBy:SORT_INDEX|sortOrder:DECREASING"
    )


def test_search_url_with_several_subcategories_opens_the_main_category() -> None:
    url = search_url(SearchSpec(l1_category_id=445, l2_category_ids=(464, 465)))
    assert url.startswith("https://www.marktplaats.nl/l/fietsen-en-brommers/#")


@pytest.mark.parametrize(
    ("url", "site"),
    [
        ("https://www.marktplaats.nl/q/fiets/", "nl"),
        ("https://marktplaats.nl/q/fiets/", "nl"),
        ("https://link.marktplaats.nl/m1", "nl"),
        ("https://www.2dehands.be/q/fiets/", "be-nl"),
        ("https://www.2ememain.be/q/velo/", "be-fr"),
        ("https://link.2ememain.be/m1", "be-fr"),
    ],
)
def test_site_of_url(url: str, site: str) -> None:
    assert site_of_url(url) == site


def test_site_of_url_refuses_lookalike_hosts() -> None:
    with pytest.raises(InvalidSearchError):
        site_of_url("https://marktplaats.nl.example.com/q/fiets/")


def test_listing_urls() -> None:
    assert listing_url("be-fr", "m2472874663") == "https://www.2ememain.be/m2472874663"
    assert app_listing_url("be-fr", "m2472874663") == "https://link.2ememain.be/m2472874663"
    assert app_listing_url("nl", "a1533245711") == "https://link.marktplaats.nl/a1533245711"


@pytest.mark.parametrize(
    ("url", "item_id"),
    [
        (
            "https://www.marktplaats.nl/v/fietsen-en-brommers/damesfietsen/m2472874605-gazelle",
            "m2472874605",
        ),
        ("https://www.marktplaats.nl/m2472874605", "m2472874605"),
        ("https://link.2dehands.be/a169423397", "a169423397"),
        ("https://www.marktplaats.nl/q/fiets/", None),
    ],
)
def test_listing_id_of_url(url: str, item_id: str | None) -> None:
    assert listing_id_of_url(url) == item_id
