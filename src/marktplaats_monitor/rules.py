"""What a search is: where it looks, and what it asks of a listing before telling anyone.

One definition shared by the dashboard's editor, the command line, the Telegram bot and the
database. In vinted-bot the field list lived in four places (form parsing, the CLI's
options, the repository's column map, the duplicate function) and they drifted; here a
`SearchDraft` validates itself when it is built, so a bad search cannot be stored whichever
way it arrives, and adding a filter means adding one field.

Filters live in one JSON column (`searches.filters_json`) rather than a column each: a new
filter is a new field with a default, not a table rebuild, and old rows read back with the
default.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator, model_validator

from marktplaats_monitor import validation
from marktplaats_monitor.marktplaats.models import PriceType
from marktplaats_monitor.marktplaats.urls import SearchSpec

# Where a must-include or exclude word is looked for. The search itself already matches
# title and description, so "title" is the useful narrowing default.
Scope = Literal["title", "title_description"]

# What quiet hours do with a match: queue it for the end of the window ("hold"), drop it,
# deliver it without a sound ("silent"), or skip it now and send one morning summary.
QuietMode = Literal["hold", "drop", "silent", "summary"]
QUIET_MODES: tuple[QuietMode, ...] = ("hold", "drop", "silent", "summary")

# The AI verdict: not asked, asked and added to the alert after it went out ("annotate"),
# or asked first, with the alert held a few seconds for the answer ("gate").
AiMode = Literal["off", "annotate", "gate"]

# The price types that carry an amount a price limit can be compared with. A "Bieden" row
# without a minimum, "n.o.t.k." or "Ruilen" has no number to compare, so limits let it
# through; the price type filter is how someone says they do not want those.
PRICED_TYPES: frozenset[PriceType] = frozenset({"FIXED", "MIN_BID", "FREE"})


class SearchFilters(BaseModel):
    """Everything a search checks itself, beyond what Marktplaats' own filters did."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # Every term must appear; a term may offer alternatives as "a|b". Matched at the start
    # of a word ("fiets" finds "fietsen"), or exactly when quoted, ignoring case and accents.
    include_terms: tuple[str, ...] = ()
    include_scope: Scope = "title"
    # None of these whole words may appear ("art" never excludes "smartphone"); a trailing
    # * matches any ending.
    exclude_terms: tuple[str, ...] = ()
    exclude_scope: Scope = "title"
    # Case-insensitive, on the title.
    regex: str | None = None
    min_price_cents: int | None = None
    max_price_cents: int | None = None
    # Empty means every price type. ("FREE",) is "only free".
    price_types: tuple[PriceType, ...] = ()
    skip_business: bool = False
    # Off by default: with the offeredSince window, a promoted row is an ad bought as a
    # DAGTOPPER when it was placed, so it is as new as any other.
    skip_promoted: bool = False
    skip_reserved: bool = True
    # "Gezocht" (wanted) ads: someone looking for the thing, not selling it.
    skip_wanted: bool = True
    require_photos: bool = False
    # Needs a postcode and distance in the search itself, which is what makes Marktplaats
    # report a distance per listing; a listing without one passes.
    max_distance_m: int | None = None
    # These two need the listing's own page: one extra request per listing that passed
    # everything cheaper.
    seller_min_age_days: int | None = None
    skip_with_bids: bool = False
    # Only announce listings at least this many percent under the search's typical price.
    deal_only_pct: int | None = None
    # HH:MM in the app's time zone; a start later than the end runs through midnight.
    quiet_start: str | None = None
    quiet_end: str | None = None
    quiet_mode: QuietMode = "hold"

    @field_validator("include_terms", "exclude_terms", mode="before")
    @classmethod
    def _words(cls, value: Any, info: Any) -> tuple[str, ...]:
        return tuple(validation.parse_words(value, field=info.field_name))

    @field_validator("regex", mode="before")
    @classmethod
    def _regex(cls, value: Any) -> str | None:
        return validation.parse_regex(value)

    @field_validator("min_price_cents", "max_price_cents", mode="before")
    @classmethod
    def _price(cls, value: Any, info: Any) -> int | None:
        return validation.parse_price_cents(value, field=info.field_name)

    @field_validator("max_distance_m", mode="before")
    @classmethod
    def _distance(cls, value: Any) -> int | None:
        return validation.parse_distance_m(value)

    @field_validator("seller_min_age_days", mode="before")
    @classmethod
    def _days(cls, value: Any) -> int | None:
        return validation.parse_count(value, field="seller_min_age_days")

    @field_validator("deal_only_pct", mode="before")
    @classmethod
    def _percent(cls, value: Any) -> int | None:
        return validation.parse_percent(value, field="deal_only_pct")

    @field_validator("quiet_start", "quiet_end", mode="before")
    @classmethod
    def _clock(cls, value: Any, info: Any) -> str | None:
        return validation.parse_hhmm(value, field=info.field_name)

    @field_validator("price_types", mode="before")
    @classmethod
    def _unique_types(cls, value: Any) -> Any:
        if isinstance(value, list | tuple):
            return tuple(dict.fromkeys(value))
        return value

    @model_validator(mode="after")
    def _coherent(self) -> Self:
        low, high = self.min_price_cents, self.max_price_cents
        if low is not None and high is not None and low > high:
            raise validation.InvalidInputError(
                "min_price_cents", "The minimum price is above the maximum."
            )
        if (self.quiet_start is None) != (self.quiet_end is None):
            raise validation.InvalidInputError(
                "quiet_end", "Quiet hours need both a start and an end."
            )
        if self.quiet_start is not None and self.quiet_start == self.quiet_end:
            raise validation.InvalidInputError(
                "quiet_end", "Quiet hours must end at a different time."
            )
        return self

    @property
    def needs_detail(self) -> bool:
        """Whether judging a listing takes a read of its own page (one request)."""
        return self.seller_min_age_days is not None or self.skip_with_bids


class SearchDraft(BaseModel):
    """Everything a person chooses about a search. Stored as is; see `db.models.Search`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    # The link the search came from (pasted, or built by the editor), to open it on the site.
    source_url: str
    spec: SearchSpec
    interval_s: int = validation.RECOMMENDED_INTERVAL_S
    filters: SearchFilters = SearchFilters()
    color: str | None = None
    notes: str | None = None
    tags: tuple[str, ...] = ()
    ai_wish: str | None = None
    ai_mode: AiMode = "off"
    # Let the model see the photos as well as the text (slower, and costs more).
    ai_photos: bool = False
    # The first check records what is there without announcing it; this sends the newest
    # match anyway, so someone setting up can see an alert arrive.
    first_run_sample: bool = False

    @field_validator("name", mode="before")
    @classmethod
    def _name(cls, value: Any) -> str:
        return validation.parse_name(value, fallback="Marktplaats")

    @field_validator("interval_s", mode="before")
    @classmethod
    def _interval(cls, value: Any) -> int:
        return validation.parse_interval(value, default=validation.RECOMMENDED_INTERVAL_S)

    @field_validator("color", mode="before")
    @classmethod
    def _color(cls, value: Any) -> str | None:
        return validation.parse_color(value)

    @field_validator("notes", mode="before")
    @classmethod
    def _notes(cls, value: Any) -> str | None:
        return validation.parse_text(value, field="notes", limit=validation.MAX_NOTES_LENGTH)

    @field_validator("ai_wish", mode="before")
    @classmethod
    def _wish(cls, value: Any) -> str | None:
        return validation.parse_text(value, field="ai_wish", limit=validation.MAX_WISH_LENGTH)

    @field_validator("tags", mode="before")
    @classmethod
    def _tags(cls, value: Any) -> tuple[str, ...]:
        return tuple(validation.parse_words(value, field="tags"))

    @model_validator(mode="after")
    def _coherent(self) -> Self:
        if self.ai_mode != "off" and self.ai_wish is None:
            raise validation.InvalidInputError(
                "ai_wish", "Describe what you are looking for, so the AI has something to judge."
            )
        return self

    @property
    def spec_key(self) -> str:
        """The search's request in canonical form: two searches with the same key fetch the
        same results, so they share one request per check."""
        return spec_key(self.spec)

    @property
    def wish_hash(self) -> str | None:
        """What an AI verdict was asked against, for its cache: the wish and whether the
        model saw photos. A changed wish is a different question."""
        if self.ai_wish is None:
            return None
        text = f"{self.ai_wish}\n{'photos' if self.ai_photos else 'text'}"
        return hashlib.sha256(text.encode()).hexdigest()[:16]


def spec_key(spec: SearchSpec) -> str:
    # Marktplaats' search ignores letter case: "Gazelle" and "gazelle" are one request.
    if spec.query is not None:
        spec = spec.model_copy(update={"query": " ".join(spec.query.casefold().split())})
    return spec.model_dump_json()


def checked[M: BaseModel](model: type[M], data: Mapping[str, Any]) -> M:
    """Build `model` from what someone typed, turning pydantic's error into ours.

    Every entry point wants one field name and one sentence to show next to it, not a
    validation report: the first problem is the one to fix first.
    """
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        first = exc.errors()[0]
        original = first.get("ctx", {}).get("error")
        if isinstance(original, validation.InvalidInputError):
            raise original from exc
        field = ".".join(str(part) for part in first["loc"]) or model.__name__
        raise validation.InvalidInputError(field, first["msg"]) from exc
