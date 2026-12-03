"""What someone types to the bot: commands in three languages, links, amounts, durations."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from marktplaats_bot.botctl.commands import (
    COMMAND_NAMES,
    Command,
    PastedLink,
    find_link,
    menus,
    parse_amount,
    parse_command,
    parse_mute,
    parse_postcode,
    parse_targets,
    postcode_site,
)

AMSTERDAM = ZoneInfo("Europe/Amsterdam")
NOW = datetime(2026, 12, 3, 15, 2, 9, tzinfo=AMSTERDAM)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("/lijst", Command("list", "")),
        ("/list", Command("list", "")),
        ("/liste", Command("list", "")),
        ("/PAUZE 3 5", Command("pause", "3 5")),
        ("/hervat@MijnMarktplaatsBot alles", Command("resume", "alles")),
        ("/silence 2h", Command("mute", "2h")),
        ("/hulp", Command("help", "")),
        ("/start ABC123", Command("start", "ABC123")),
    ],
)
def test_commands_work_in_every_language(text: str, expected: Command) -> None:
    assert parse_command(text, "MijnMarktplaatsBot") == expected


@pytest.mark.parametrize("text", ["/lijst@AndereBot", "/onbekend", "lijst", "", None])
def test_other_bots_commands_unknown_commands_and_plain_text_are_not_commands(
    text: str | None,
) -> None:
    assert parse_command(text, "MijnMarktplaatsBot") is None


def test_every_language_names_every_command_within_telegrams_rules() -> None:
    commands = {name for names in COMMAND_NAMES.values() for _, name in names}
    for names in COMMAND_NAMES.values():
        assert {name for _, name in names} == commands
        assert all(word.isascii() and word.islower() and len(word) <= 32 for word, _ in names)


def test_the_menu_is_set_per_language_and_as_default() -> None:
    calls = menus("nl")
    assert [call.get("language_code") for call in calls] == ["nl", "en", "fr", None]
    assert calls[-1]["commands"] == calls[0]["commands"]
    first = calls[2]["commands"][0]  # type: ignore[index]
    assert first["command"] == "liste" and 3 <= len(first["description"]) <= 256


# --- Links ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "Kijk https://www.marktplaats.nl/q/racefiets/#PriceCentsTo:40000 leuk!",
            PastedLink(
                "https://www.marktplaats.nl/q/racefiets/#PriceCentsTo:40000", "search", "nl"
            ),
        ),
        (
            "www.2dehands.be/l/fietsen-en-brommers/",
            PastedLink("https://www.2dehands.be/l/fietsen-en-brommers/", "search", "be-nl"),
        ),
        (
            "https://www.marktplaats.nl/v/fietsen/racefietsen/m2472737334-gazelle.",
            PastedLink(
                "https://www.marktplaats.nl/v/fietsen/racefietsen/m2472737334-gazelle",
                "listing",
                "nl",
                "m2472737334",
            ),
        ),
        (
            "https://link.marktplaats.nl/m2472737334",
            PastedLink("https://link.marktplaats.nl/m2472737334", "listing", "nl", "m2472737334"),
        ),
        (
            "https://www.2ememain.be/v/velos/m2133604612-velo",
            PastedLink(
                "https://www.2ememain.be/v/velos/m2133604612-velo",
                "listing",
                "be-fr",
                "m2133604612",
            ),
        ),
    ],
)
def test_links_are_found_in_share_text_and_classified(text: str, expected: PastedLink) -> None:
    assert find_link(text) == expected


@pytest.mark.parametrize(
    "text", ["https://www.vinted.nl/catalog", "geen link hier", "marktplaatsen.nl"]
)
def test_other_sites_are_not_links(text: str) -> None:
    assert find_link(text) is None


# --- Values ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("300", 30000),
        ("€ 300", 30000),
        ("300,50", 30050),
        ("12.5", 1250),
        ("300 euro", 30000),
        ("geen", "none"),
        ("0", "none"),
        ("veel", None),
        ("-5", None),
    ],
)
def test_amounts(text: str, expected: int | str | None) -> None:
    assert parse_amount(text) == expected


@pytest.mark.parametrize(
    ("text", "site", "expected"),
    [
        ("1012 ab", "nl", "1012AB"),
        ("1012AB", "nl", "1012AB"),
        ("9000", "be-nl", "9000"),
        ("9000", "nl", None),
        ("10123", "nl", None),
    ],
)
def test_postcodes(text: str, site: str, expected: str | None) -> None:
    assert parse_postcode(text, site) == expected  # type: ignore[arg-type]


def test_the_postcode_says_which_country() -> None:
    assert (postcode_site("1012 AB"), postcode_site("9000"), postcode_site("x")) == (
        "nl",
        "be-nl",
        None,
    )


@pytest.mark.parametrize(
    ("args", "seconds"),
    [("", 3600), ("30m", 1800), ("2u", 7200), ("2 h", 7200), ("1 dag", 86400), ("3 heures", 10800)],
)
def test_mute_durations(args: str, seconds: int) -> None:
    request = parse_mute(args, NOW)
    assert request is not None and request.until == int(NOW.timestamp()) + seconds


def test_mute_until_tomorrow_morning_in_the_users_time_zone() -> None:
    request = parse_mute("morgen", NOW)
    assert request is not None
    assert request.until == int(datetime(2026, 12, 4, 8, 0, tzinfo=AMSTERDAM).timestamp())


def test_mute_until_the_morning_in_the_night_means_this_morning() -> None:
    night = datetime(2026, 12, 4, 2, 30, tzinfo=AMSTERDAM)

    request = parse_mute("morgen", night)

    assert request is not None
    assert request.until == int(datetime(2026, 12, 4, 8, 0, tzinfo=AMSTERDAM).timestamp())


@pytest.mark.parametrize("args", ["uit", "off", "fin"])
def test_mute_off(args: str) -> None:
    assert parse_mute(args, NOW) is not None and parse_mute(args, NOW).until is None  # type: ignore[union-attr]


@pytest.mark.parametrize("args", ["8 dagen", "0m", "soms"])
def test_mute_refuses_what_it_cannot_mean(args: str) -> None:
    assert parse_mute(args, NOW) is None


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ("3", [3]),
        ("3 5", [3, 5]),
        ("#3, #5", [3, 5]),
        ("alles", "all"),
        ("tout", "all"),
        ("", None),
        ("drie", None),
    ],
)
def test_pause_targets(args: str, expected: list[int] | str | None) -> None:
    assert parse_targets(args) == expected
