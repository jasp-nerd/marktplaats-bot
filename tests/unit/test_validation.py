"""The checks every entry point shares, so the dashboard, CLI and bot cannot disagree."""

from __future__ import annotations

import pytest

from marktplaats_monitor import validation
from marktplaats_monitor.rules import SearchFilters, checked
from marktplaats_monitor.validation import InvalidInputError


@pytest.mark.parametrize(
    ("typed", "expected"),
    [("12,50", 1250), ("12.5", 1250), (" 30 ", 3000), ("1.250,50", 125_050), ("€ 7", 700)],
)
def test_prices_accept_the_ways_people_write_them(typed: str, expected: int) -> None:
    assert validation.parse_price_cents(typed) == expected


def test_a_whole_number_from_code_is_already_cents() -> None:
    assert validation.parse_price_cents(1250) == 1250


def test_a_blank_price_means_no_limit() -> None:
    assert validation.parse_price_cents("  ") is None


@pytest.mark.parametrize("typed", ["abc", "NaN", "sNaN", "Infinity", "1e999", "-5"])
def test_prices_that_are_not_prices_are_refused_not_dropped(typed: str) -> None:
    """The dashboard used to store all of these as "no limit", silently."""
    with pytest.raises(InvalidInputError):
        validation.parse_price_cents(typed)


@pytest.mark.parametrize("typed", ["-5", "0", "1", "abc", "1.5", str(10**20)])
def test_intervals_out_of_range_are_refused_not_clamped(typed: str) -> None:
    """-5 used to become the floor, the most aggressive interval allowed."""
    with pytest.raises(InvalidInputError):
        validation.parse_interval(typed, default=60)


def test_a_blank_interval_takes_the_default() -> None:
    assert validation.parse_interval("", default=60) == 60


def test_two_seconds_is_the_shortest_interval() -> None:
    assert validation.parse_interval("2", default=5) == 2


def test_an_invalid_regex_is_refused_with_the_reason() -> None:
    with pytest.raises(InvalidInputError, match="does not work"):
        validation.parse_regex("gazelle (heren")


def test_quiet_hours_need_both_ends() -> None:
    with pytest.raises(InvalidInputError, match="both"):
        checked(SearchFilters, {"quiet_start": "23:00"})


def test_quiet_hours_are_normalised() -> None:
    filters = checked(SearchFilters, {"quiet_start": "7:05", "quiet_end": "23:00"})

    assert (filters.quiet_start, filters.quiet_end) == ("07:05", "23:00")


def test_an_empty_quiet_window_is_refused() -> None:
    with pytest.raises(InvalidInputError, match="different time"):
        checked(SearchFilters, {"quiet_start": "23:00", "quiet_end": "23:00"})


def test_a_minimum_above_the_maximum_is_refused() -> None:
    with pytest.raises(InvalidInputError, match="above the maximum"):
        checked(SearchFilters, {"min_price_cents": "50", "max_price_cents": "20"})


def test_colours_are_normalised() -> None:
    assert validation.parse_color("2d6cc0") == "#2D6CC0"


@pytest.mark.parametrize("typed", ["0", "100"])
def test_deal_percentages_stay_between_1_and_99(typed: str) -> None:
    with pytest.raises(InvalidInputError):
        validation.parse_percent(typed, field="deal")


@pytest.mark.parametrize("metres", [0, 500_001])
def test_distances_stay_within_the_country(metres: int) -> None:
    with pytest.raises(InvalidInputError):
        validation.parse_distance_m(metres)


def test_long_names_are_refused() -> None:
    with pytest.raises(InvalidInputError):
        validation.parse_name("x" * 500, fallback="x")


def test_time_zones_are_checked() -> None:
    assert validation.parse_timezone(":Europe/Amsterdam") == "Europe/Amsterdam"
    with pytest.raises(InvalidInputError):
        validation.parse_timezone("Mars/Olympus")


def test_folding_ignores_case_accents_and_curly_quotes() -> None:
    curly = "Caf\u00e9 \u201cLevi\u2019s\u201d"
    assert validation.fold(curly) == validation.fold('cafe "levi\'s"')
