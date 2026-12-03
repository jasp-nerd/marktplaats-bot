"""Turning what someone typed into values a search can safely hold.

The dashboard, the CLI and the Telegram bot all accept the same inputs, and in vinted-bot
they had started to disagree: the CLI refused "12,50" as a price while the dashboard stored
it as "no limit", and a negative interval became the fastest one allowed. Every entry point
goes through these, by way of the `SearchFilters` model in `rules.py`, so a bad search cannot
be stored whichever way it arrives.

This module is a leaf: it imports nothing of ours, so the settings, the database layer and
the engine can all use it without depending on each other.

Each helper accepts either the raw text or an already-typed value, returns the normalised
form, and raises `InvalidInputError` with a sentence fit to show the person who typed it.
"""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# Matching is case-insensitive everywhere a person types a pattern, because nobody
# expects "Gazelle" and "gazelle" to be different listings.
TITLE_REGEX_FLAGS = re.IGNORECASE

# Marktplaats' search shows a new listing 4 to 8 seconds after it is placed (measured), so
# checking more often than every two seconds finds nothing sooner; it only spends requests.
MIN_INTERVAL_S = 2
# The default for a new search: seconds behind the index, at a pace one address keeps up
# with many searches at once.
RECOMMENDED_INTERVAL_S = 5
MAX_INTERVAL_S = 86_400
# A million euros in cents: past that a "limit" is a typo, not a budget.
MAX_PRICE_CENTS = 100_000_000
MAX_NAME_LENGTH = 120
MAX_WORDS = 50
MAX_WORD_LENGTH = 100
MAX_REGEX_LENGTH = 500
MAX_NOTES_LENGTH = 2_000
MAX_WISH_LENGTH = 2_000
# Further than this is the whole country and then some: Marktplaats' own radius list ends
# at 200 km.
MAX_DISTANCE_M = 500_000

_HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
_COLOR = re.compile(r"^#?([0-9a-fA-F]{6})$")
_WORD_SPLIT = re.compile(r"[,\n]")
_CENT = Decimal("0.01")


class InvalidInputError(ValueError):
    """Something typed into a search cannot be used, with a message saying why."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field
        self.message = message


def parse_price_cents(value: str | int | Decimal | None, *, field: str = "price") -> int | None:
    """A price limit in euros as typed, returned in cents. Blank means no limit.

    "12,50" is how most Dutch and Belgian people write twelve and a half. Treating it as
    "no limit", as an early dashboard did, turns a budget into a firehose. An `int` is taken
    to be cents already: that is what every stored value and every API amount is.
    """
    if value is None:
        return None
    cents = value if isinstance(value, int) else _euros_to_cents(str(value), field=field)
    if cents is None:
        return None
    if cents < 0:
        raise InvalidInputError(field, "A price cannot be negative.")
    if cents > MAX_PRICE_CENTS:
        raise InvalidInputError(field, "That price is too large to be a real limit.")
    return cents


def _euros_to_cents(raw: str, *, field: str) -> int | None:
    text = raw.strip().replace(" ", "").removeprefix("€").removeprefix("EUR")
    if not text:
        return None
    if "," in text and "." in text:
        # 1.250,50: dots group thousands, the comma is the decimal point.
        text = text.replace(".", "").replace(",", ".")
    elif "," in text:
        text = text.replace(",", ".")
    try:
        amount = Decimal(text)
    except InvalidOperation as exc:
        raise InvalidInputError(field, f"{raw!r} is not a price.") from exc
    if not amount.is_finite():
        raise InvalidInputError(field, f"{raw!r} is not a price.")
    if abs(amount) * 100 > MAX_PRICE_CENTS:
        # Checked before rounding: 1e999 euros does not fit Decimal's precision.
        raise InvalidInputError(field, "That price is too large to be a real limit.")
    return int((amount.quantize(_CENT) * 100).to_integral_value())


def parse_interval(value: str | int | None, *, default: int) -> int:
    """Seconds between checks. Blank means the default; out of range is refused, not clamped.

    Clamping is how "-5" once became "as fast as allowed". Saying no is kinder than quietly
    doing the opposite of what was meant.
    """
    if value is None or (isinstance(value, str) and not value.strip()):
        return default
    try:
        seconds = int(str(value).strip())
    except ValueError as exc:
        raise InvalidInputError(
            "interval", "The interval must be a whole number of seconds."
        ) from exc
    if seconds < MIN_INTERVAL_S:
        raise InvalidInputError("interval", f"The shortest interval is {MIN_INTERVAL_S} seconds.")
    if seconds > MAX_INTERVAL_S:
        raise InvalidInputError("interval", "Check at least once a day (86400 seconds).")
    return seconds


def parse_words(value: str | list[str] | tuple[str, ...] | None, *, field: str) -> list[str]:
    """A list of words or phrases, from comma- or line-separated text."""
    if value is None:
        return []
    parts = _WORD_SPLIT.split(value) if isinstance(value, str) else value
    words: list[str] = []
    for part in parts:
        word = part.strip()
        if not word or word in words:
            continue
        if len(word) > MAX_WORD_LENGTH:
            raise InvalidInputError(field, f"{word[:20]!r}... is too long for a keyword.")
        words.append(word)
    if len(words) > MAX_WORDS:
        raise InvalidInputError(field, f"At most {MAX_WORDS} keywords.")
    return words


def parse_regex(value: str | None) -> str | None:
    """A regular expression for titles, compiled now so a typo fails here, not at 3am."""
    if value is None or not value.strip():
        return None
    pattern = value.strip()
    if len(pattern) > MAX_REGEX_LENGTH:
        raise InvalidInputError("regex", "That pattern is too long.")
    try:
        re.compile(pattern, TITLE_REGEX_FLAGS)
    except re.error as exc:
        raise InvalidInputError("regex", f"That pattern does not work: {exc}.") from exc
    return pattern


def parse_hhmm(value: str | None, *, field: str) -> str | None:
    """A time of day as HH:MM, 24-hour."""
    if value is None or not value.strip():
        return None
    match = _HHMM.match(value.strip())
    if match is None:
        raise InvalidInputError(field, f"{value!r} is not a time like 23:00.")
    return f"{int(match.group(1)):02d}:{match.group(2)}"


def parse_color(value: str | None) -> str | None:
    """A hex colour as #RRGGBB."""
    if value is None or not value.strip():
        return None
    match = _COLOR.match(value.strip())
    if match is None:
        raise InvalidInputError("color", f"{value!r} is not a colour like #116DB4.")
    return f"#{match.group(1).upper()}"


def parse_percent(value: str | int | None, *, field: str) -> int | None:
    """A whole percentage strictly between 0 and 100."""
    whole = parse_count(value, field=field)
    if whole is not None and not 1 <= whole <= 99:  # noqa: PLR2004 - the bounds of a percentage
        raise InvalidInputError(field, "Pick a percentage between 1 and 99.")
    return whole


def parse_count(value: str | int | None, *, field: str) -> int | None:
    """A whole number of zero or more; blank is None."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        whole = int(str(value).strip())
    except ValueError as exc:
        raise InvalidInputError(field, f"{value!r} is not a whole number.") from exc
    if whole < 0:
        raise InvalidInputError(field, "That cannot be negative.")
    return whole


def parse_distance_m(value: str | int | None, *, field: str = "max_distance_m") -> int | None:
    """A distance in metres, at least one and no further than the country is wide."""
    metres = parse_count(value, field=field)
    if metres is not None and not 1 <= metres <= MAX_DISTANCE_M:
        raise InvalidInputError(field, "Pick a distance between 1 metre and 500 km.")
    return metres


def parse_name(value: str | None, *, fallback: str) -> str:
    """A display name, falling back when blank and refusing a novel."""
    name = (value or "").strip() or fallback
    if len(name) > MAX_NAME_LENGTH:
        raise InvalidInputError("name", f"Keep the name under {MAX_NAME_LENGTH} characters.")
    return name


def parse_text(value: str | None, *, field: str, limit: int) -> str | None:
    """Free text such as notes or an AI wish: trimmed, None when blank, refused when huge."""
    text = (value or "").strip()
    if len(text) > limit:
        raise InvalidInputError(field, f"Keep this under {limit} characters.")
    return text or None


def parse_timezone(value: str) -> str:
    """An IANA time zone name such as Europe/Amsterdam."""
    name = value.strip().lstrip(":")
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise InvalidInputError(
            "timezone", f"{value!r} is not a time zone like Europe/Amsterdam."
        ) from exc
    return name


# Typographic apostrophes, quotes and dashes as their plain keyboard forms. Phones use the
# curly ones, a typed exclude word the straight one, so "levi's" never matched "Levi's".
_PLAIN_PUNCTUATION = str.maketrans(
    {
        **dict.fromkeys("‘’‚‛ʼ`´′", "'"),  # noqa: RUF001
        **dict.fromkeys("“”„‟«»″", '"'),
        **dict.fromkeys("‐‑‒–—―−", "-"),  # noqa: RUF001
    }
)


def fold(text: str) -> str:
    """Lower-case, strip accents and straighten quotes, so 'Café' and 'cafe', or a curly
    and a straight apostrophe, compare equal."""
    plain = text.translate(_PLAIN_PUNCTUATION)
    decomposed = unicodedata.normalize("NFKD", plain.casefold())
    return "".join(char for char in decomposed if not unicodedata.combining(char))
