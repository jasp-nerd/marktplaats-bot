"""Reading what someone typed to the bot: commands, pasted links, durations, amounts.

Pure functions, no Telegram and no database, so every rule here is tested on its own.

Commands work in Dutch, English and French whatever language the person's Telegram is set
to: `/lijst`, `/list` and `/liste` are one command. The menu Telegram shows (setMyCommands)
lists each language's own names, so a Dutch phone sees /lijst and a French one /liste.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Final, Literal

from marktplaats_monitor.i18n import LANGUAGES, Language, t
from marktplaats_monitor.marktplaats import urls
from marktplaats_monitor.marktplaats.errors import InvalidSearchError
from marktplaats_monitor.marktplaats.models import SiteKey

CommandName = Literal[
    "start", "list", "plan", "pause", "resume", "mute", "status", "postcode", "ai", "help"
]

# What each language calls each command, in menu order. Telegram allows [a-z0-9_]{1,32}.
COMMAND_NAMES: Final[dict[Language, tuple[tuple[str, CommandName], ...]]] = {
    "nl": (
        ("lijst", "list"),
        ("zoek", "plan"),
        ("pauze", "pause"),
        ("hervat", "resume"),
        ("stil", "mute"),
        ("status", "status"),
        ("postcode", "postcode"),
        ("ai", "ai"),
        ("help", "help"),
        ("start", "start"),
    ),
    "en": (
        ("list", "list"),
        ("find", "plan"),
        ("pause", "pause"),
        ("resume", "resume"),
        ("mute", "mute"),
        ("status", "status"),
        ("postcode", "postcode"),
        ("ai", "ai"),
        ("help", "help"),
        ("start", "start"),
    ),
    "fr": (
        ("liste", "list"),
        ("cherche", "plan"),
        ("pause", "pause"),
        ("reprendre", "resume"),
        ("silence", "mute"),
        ("statut", "status"),
        ("codepostal", "postcode"),
        ("ia", "ai"),
        ("aide", "help"),
        ("start", "start"),
    ),
}
ALIASES: Final[dict[str, CommandName]] = {
    name: command for names in COMMAND_NAMES.values() for name, command in names
} | {"hulp": "help"}

# A Marktplaats, 2dehands or 2ememain address anywhere in a message, share text and all.
_LINK = re.compile(
    r"(?i)\b(?:https?://)?(?:[a-z0-9-]+\.)*(?:marktplaats\.nl|2dehands\.be|2ememain\.be)"
    r"(?:/[^\s<>\"']*)?"
)
_COMMAND = re.compile(r"^/([A-Za-z0-9_]{1,32})(?:@([A-Za-z0-9_]{3,64}))?(?:\s+(.*))?$", re.S)
_NL_POSTCODE = re.compile(r"^(\d{4})\s?([A-Za-z]{2})$")
_BE_POSTCODE = re.compile(r"^\d{4}$")
_AMOUNT = re.compile(r"^(?:€|eur|euro)?\s*(\d{1,7})(?:[.,](\d{1,2}))?\s*(?:€|eur|euro)?$", re.I)
_DURATION = re.compile(
    r"^(\d{1,3})\s*(m|min|mins|minuten|minutes|u|h|uur|hour|hours|heure|heures|d|dag|dagen|day|days|j|jour|jours)$",
    re.I,
)
_UNIT_S: Final = {
    "m": 60, "min": 60, "mins": 60, "minuten": 60, "minutes": 60,
    "u": 3600, "h": 3600, "uur": 3600, "hour": 3600, "hours": 3600, "heure": 3600, "heures": 3600,
    "d": 86400, "dag": 86400, "dagen": 86400, "day": 86400, "days": 86400,
    "j": 86400, "jour": 86400, "jours": 86400,
}  # fmt: skip
_OFF_WORDS: Final = frozenset({"uit", "off", "stop", "fin"})
_TOMORROW_WORDS: Final = frozenset({"morgen", "tomorrow", "demain"})
_NONE_WORDS: Final = frozenset({"geen", "none", "no", "aucun", "nee", "non", "-", "0"})
_ALL_WORDS: Final = frozenset({"alles", "all", "tout", "tous", "alle"})

DEFAULT_MUTE_S: Final = 3600
MAX_MUTE_S: Final = 7 * 86400
# "/stil morgen" mutes until the next time it is this time: tomorrow, or this morning when
# it is said in the night (as the dashboard's "until the morning" button does).
MORNING: Final = time(8, 0)
# Radius choices offered when a search is pasted; None means the whole country.
RADII_KM: Final[tuple[int | None, ...]] = (5, 10, 25, 50, None)


@dataclass(frozen=True, slots=True)
class Command:
    name: CommandName
    args: str


def parse_command(text: str | None, bot_username: str | None) -> Command | None:
    """A command for this bot, or None for plain text, an unknown command, or a command
    addressed to another bot in a group (`/list@otherbot`)."""
    match = _COMMAND.match((text or "").strip())
    if match is None:
        return None
    word, target, args = match.group(1).lower(), match.group(2), match.group(3) or ""
    if target and bot_username and target.lower() != bot_username.lower():
        return None
    name = ALIASES.get(word)
    return Command(name, args.strip()) if name else None


def menu(language: Language) -> list[dict[str, str]]:
    """The command menu for `setMyCommands` in one language."""
    return [
        {"command": word, "description": t(f"bot.menu.{command}", language)}
        for word, command in COMMAND_NAMES[language]
    ]


def menus(default: Language) -> list[dict[str, object]]:
    """Every `setMyCommands` call: one per language, plus the default for everyone else."""
    calls: list[dict[str, object]] = [
        {"commands": menu(language), "language_code": language} for language in LANGUAGES
    ]
    calls.append({"commands": menu(default)})
    return calls


# --- Links ----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PastedLink:
    """A Marktplaats address found in a message, and what it points at."""

    url: str
    # A search (or a seller's page, which is a search of their listings), one listing, or
    # a share link only the site can expand.
    kind: Literal["search", "listing", "short"]
    site: SiteKey
    item_id: str | None = None


def find_link(text: str | None) -> PastedLink | None:
    """The first Marktplaats, 2dehands or 2ememain link in `text`, classified."""
    match = _LINK.search(text or "")
    if match is None:
        return None
    url = match.group(0).rstrip(".,;:!?)")
    if not re.match(r"(?i)^https?://", url):
        url = f"https://{url}"
    try:
        site = urls.site_of_url(url)
    except InvalidSearchError:
        return None
    if item_id := urls.listing_id_of_url(url):
        return PastedLink(url, "listing", site, item_id)
    if urls.is_short_link(url):
        return PastedLink(url, "short", site)
    return PastedLink(url, "search", site)


# --- Values ---------------------------------------------------------------------------


def parse_postcode(text: str, site: SiteKey = "nl") -> str | None:
    """A Dutch postcode as Marktplaats writes it ("1012AB"), a Belgian one ("9000"), or None."""
    value = text.strip()
    if site == "nl":
        match = _NL_POSTCODE.match(value)
        return f"{match.group(1)}{match.group(2).upper()}" if match else None
    return value if _BE_POSTCODE.match(value) else None


def postcode_site(text: str) -> SiteKey | None:
    """Which country a typed postcode belongs to: four digits and two letters is Dutch."""
    value = text.strip()
    if _NL_POSTCODE.match(value):
        return "nl"
    return "be-nl" if _BE_POSTCODE.match(value) else None


def parse_amount(text: str) -> int | Literal["none"] | None:
    """Euros typed as "300", "€ 300", "300,50" in cents; "geen" for no limit; else None."""
    value = text.strip().lower()
    if value in _NONE_WORDS:
        return "none"
    match = _AMOUNT.match(value)
    if match is None:
        return None
    cents = int(match.group(1)) * 100
    if match.group(2):
        cents += int(match.group(2).ljust(2, "0"))
    return cents or "none"


@dataclass(frozen=True, slots=True)
class MuteRequest:
    # Unix seconds to stay quiet until, or None to end a mute.
    until: int | None


def parse_mute(args: str, now: datetime) -> MuteRequest | None:
    """`/stil` arguments: nothing (an hour), "30m", "2u", "1 dag", "morgen", "uit".

    `now` must carry the user's time zone, so "morgen" means their eight o'clock: the
    next one, so at two in the night it is this morning's.
    Returns None for anything else, so the bot can explain the options.
    """
    value = args.strip().lower()
    if not value:
        return MuteRequest(int(now.timestamp()) + DEFAULT_MUTE_S)
    if value in _OFF_WORDS:
        return MuteRequest(None)
    if value in _TOMORROW_WORDS:
        morning = datetime.combine(now.date(), MORNING, tzinfo=now.tzinfo)
        if morning <= now:
            morning += timedelta(days=1)
        return MuteRequest(int(morning.timestamp()))
    match = _DURATION.match(value)
    if match is None:
        return None
    seconds = int(match.group(1)) * _UNIT_S[match.group(2).lower()]
    if not 0 < seconds <= MAX_MUTE_S:
        return None
    return MuteRequest(int(now.timestamp()) + seconds)


def parse_targets(args: str) -> list[int] | Literal["all"] | None:
    """The searches `/pauze` and `/hervat` name: numbers ("3", "3 5"), "alles", or None."""
    value = args.strip().lower()
    if value in _ALL_WORDS:
        return "all"
    numbers = [part.lstrip("#") for part in re.split(r"[\s,]+", value) if part]
    if not numbers or not all(part.isdigit() for part in numbers):
        return None
    return [int(part) for part in numbers]
