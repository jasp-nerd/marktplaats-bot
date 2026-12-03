"""The search editor's form, both ways: a stored search as the fields it shows, and the
posted fields as a `SearchDraft`.

The field names are `rules.SearchFilters` and `SearchDraft`'s own, so nothing is renamed on
the way; what the form says differently (euros typed as "12,50", kilometres, a colour
slot 1-7, one subcategory) is turned into the model's units here. Validation itself is the
model's: a bad value raises `InvalidInputError` naming its field, and `message` puts that
in the reader's words.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Final, get_args

from marktplaats_monitor import validation
from marktplaats_monitor.ai.planner import PlannedSearch
from marktplaats_monitor.botctl.commands import parse_postcode
from marktplaats_monitor.db.models import Search
from marktplaats_monitor.i18n import Language, t
from marktplaats_monitor.marktplaats import taxonomy
from marktplaats_monitor.marktplaats.errors import InvalidSearchError
from marktplaats_monitor.marktplaats.models import PriceType, SiteKey
from marktplaats_monitor.marktplaats.urls import SearchSpec, search_url
from marktplaats_monitor.rules import QUIET_MODES, SearchDraft, SearchFilters, checked
from marktplaats_monitor.web import views

# How often to check, offered as chips; the default is the second.
INTERVALS: Final = (2, 5, 10, 30, 60, 300)
# The price types worth choosing between, in the order Marktplaats lists them.
PRICE_TYPE_CHOICES: Final[tuple[PriceType, ...]] = (
    "FIXED",
    "MIN_BID",
    "FAST_BID",
    "SEE_DESCRIPTION",
    "FREE",
    "EXCHANGE",
    "NOTK",
)
_SWITCHES: Final = (
    "skip_business",
    "skip_promoted",
    "skip_reserved",
    "skip_wanted",
    "require_photos",
    "skip_with_bids",
)
_SITES: Final[tuple[str, ...]] = get_args(SiteKey)
_ON: Final = frozenset({"1", "on", "true", "yes"})


def _text(form: Mapping[str, Any], key: str) -> str:
    value = form.get(key)
    return value.strip() if isinstance(value, str) else ""


def _list(form: Any, key: str) -> list[str]:
    if hasattr(form, "getlist"):
        raw = form.getlist(key)
    else:
        value = form.get(key)
        raw = value if isinstance(value, list) else [] if value is None else [value]
    return [str(item).strip() for item in raw if str(item).strip()]


def _int(raw: str) -> int | None:
    return int(raw) if raw.isdigit() else None


def _on(form: Mapping[str, Any], key: str) -> bool:
    value = form.get(key)
    if isinstance(value, bool):
        return value
    return isinstance(value, str) and value.strip().lower() in _ON


def blank(site: SiteKey = "nl") -> dict[str, Any]:
    """The fields of a new search."""
    defaults = SearchFilters()
    return {
        "name": "",
        "url": "",
        # The link the fields were last filled from: while the link is still that one, the
        # fields say what to search (see `fields_win`). Empty: a link pasted without the
        # page's script, which then wins over the fields.
        "filled_from": "",
        # "Describe what you want", on a new search with AI on.
        "describe": "",
        "site": site,
        "query": "",
        "l1_category_id": None,
        "l2_category_id": None,
        "postcode": "",
        "distance_km": None,
        "attr_ids": set(),
        "include_terms": "",
        "include_scope": defaults.include_scope,
        "exclude_terms": "",
        "exclude_scope": defaults.exclude_scope,
        "regex": "",
        "min_price_cents": None,
        "max_price_cents": None,
        "price_types": [],
        **{key: getattr(defaults, key) for key in _SWITCHES},
        "seller_min_age_days": None,
        "deal_only_pct": None,
        "interval_s": validation.RECOMMENDED_INTERVAL_S,
        "quiet_start": None,
        "quiet_end": None,
        "quiet_mode": defaults.quiet_mode,
        "color": None,
        "tags": "",
        "notes": "",
        "ai_wish": "",
        "ai_mode": "off",
        "ai_photos": False,
        "route_all": True,
        "dest_ids": set(),
    }


def from_link(spec: SearchSpec, link: str, values: dict[str, Any]) -> dict[str, Any]:
    """The fields filled from a pasted link: what it searches, and its price range in the
    price fields (as a stored search shows it), so changing one changes what is asked."""
    low, high = _link_price(spec)
    return {
        **from_spec(spec, values),
        "url": link,
        "filled_from": link,
        "min_price_cents": low,
        "max_price_cents": high,
    }


def from_plan(planned: PlannedSearch, values: dict[str, Any]) -> dict[str, Any]:
    """The fields filled from the AI's proposal, for the person to check before saving.
    Any link goes: the proposal is made of fields. The verdict starts at "add it after"."""
    spec = planned.spec
    return {
        **values,
        "url": "",
        "filled_from": "",
        "site": spec.site,
        "query": spec.query or "",
        "l1_category_id": spec.l1_category_id,
        "l2_category_id": spec.l2_category_ids[0] if spec.l2_category_ids else None,
        "attr_ids": set(),
        "min_price_cents": planned.min_price_cents,
        "max_price_cents": planned.max_price_cents,
        "exclude_terms": ", ".join(planned.exclude_words),
        "ai_wish": planned.wish,
        "ai_mode": values["ai_mode"] if values["ai_mode"] != "off" else "annotate",
    }


def fields_win(values: Mapping[str, Any], search: Search | None) -> bool:
    """Whether the fields say what to search though there is a link: the link is the one
    the fields were filled from (or the stored search's own), so any field changed since
    is a change the person made on purpose."""
    link = values["url"]
    return bool(link) and (
        link == values["filled_from"] or (search is not None and link == search.source_url)
    )


def from_spec(spec: SearchSpec, values: dict[str, Any]) -> dict[str, Any]:
    """The "what" fields filled from a search's request."""
    return {
        **values,
        "site": spec.site,
        "query": spec.query or "",
        "l1_category_id": spec.l1_category_id,
        "l2_category_id": spec.l2_category_ids[0] if spec.l2_category_ids else None,
        "postcode": spec.postcode or "",
        "distance_km": spec.distance_m // 1000 if spec.distance_m else None,
        "attr_ids": set(spec.attributes_by_id),
    }


_PRICE_RANGE: Final = "PriceCents:"


def _link_price(spec: SearchSpec) -> tuple[int | None, int | None]:
    """The price range a pasted link asked Marktplaats for, in cents."""
    for entry in spec.ranges:
        if entry.startswith(_PRICE_RANGE):
            low, _, high = entry.removeprefix(_PRICE_RANGE).partition(":")
            return (int(low) if low.isdigit() else None, int(high) if high.isdigit() else None)
    return None, None


def from_search(search: Search, dest_ids: list[int]) -> dict[str, Any]:
    """The fields of a stored search, as the editor shows them. A price the link asked for
    shows in the price fields, so changing it there changes what Marktplaats is asked."""
    filters = search.filters
    values = from_spec(search.spec, blank(search.site))
    link_low, link_high = _link_price(search.spec)
    values.update(
        {
            "name": search.name,
            "url": search.source_url,
            "filled_from": search.source_url,
            "include_terms": ", ".join(filters.include_terms),
            "include_scope": filters.include_scope,
            "exclude_terms": ", ".join(filters.exclude_terms),
            "exclude_scope": filters.exclude_scope,
            "regex": filters.regex or "",
            "min_price_cents": filters.min_price_cents
            if filters.min_price_cents is not None
            else link_low,
            "max_price_cents": filters.max_price_cents
            if filters.max_price_cents is not None
            else link_high,
            "price_types": list(filters.price_types),
            **{key: getattr(filters, key) for key in _SWITCHES},
            "seller_min_age_days": filters.seller_min_age_days,
            "deal_only_pct": filters.deal_only_pct,
            "interval_s": search.interval_s,
            "quiet_start": filters.quiet_start,
            "quiet_end": filters.quiet_end,
            "quiet_mode": filters.quiet_mode,
            "color": views.color_slot(search.color),
            "tags": ", ".join(search.tags),
            "notes": search.notes or "",
            "ai_wish": search.ai_wish or "",
            "ai_mode": search.ai_mode,
            "ai_photos": search.ai_photos,
            "route_all": search.route_all,
            "dest_ids": set(dest_ids),
        }
    )
    return values


def read(form: Any) -> tuple[dict[str, Any], dict[str, str]]:
    """The posted fields as the editor shows them again, and the raw texts that only the
    model can judge (prices, numbers), keyed by field."""
    site = _text(form, "site")
    values = blank(site if site in _SITES else "nl")  # type: ignore[arg-type]
    radius = _int(_text(form, "distance_km"))
    interval = _int(_text(form, "interval_s"))
    color = _int(_text(form, "color"))
    quiet_mode = _text(form, "quiet_mode")
    values.update(
        {
            "name": _text(form, "name"),
            "url": _text(form, "url"),
            "filled_from": _text(form, "filled_from"),
            "describe": _text(form, "describe")[: validation.MAX_WISH_LENGTH],
            "query": _text(form, "query"),
            "l1_category_id": _int(_text(form, "l1_category_id")),
            "l2_category_id": _int(_text(form, "l2_category_id")),
            "postcode": _text(form, "postcode"),
            "distance_km": radius,
            "attr_ids": {int(v) for v in _list(form, "attr_ids") if v.isdigit()},
            "include_terms": _text(form, "include_terms"),
            "include_scope": _scope(_text(form, "include_scope")),
            "exclude_terms": _text(form, "exclude_terms"),
            "exclude_scope": _scope(_text(form, "exclude_scope")),
            "regex": _text(form, "regex"),
            "price_types": [p for p in PRICE_TYPE_CHOICES if p in _list(form, "price_types")],
            **{key: _on(form, key) for key in _SWITCHES},
            "interval_s": interval or validation.RECOMMENDED_INTERVAL_S,
            "quiet_start": _text(form, "quiet_start") or None,
            "quiet_end": _text(form, "quiet_end") or None,
            "quiet_mode": quiet_mode if quiet_mode in QUIET_MODES else "hold",
            "color": color if color and 1 <= color <= len(views.COLORS) else None,
            "tags": _text(form, "tags"),
            "notes": _text(form, "notes"),
            "ai_wish": _text(form, "ai_wish"),
            "ai_mode": _ai_mode(_text(form, "ai_mode")),
            "ai_photos": _on(form, "ai_photos"),
            # Only "0" means "the ones ticked"; a form without the choice keeps "everywhere".
            "route_all": _text(form, "route_all") != "0",
            "dest_ids": {int(v) for v in _list(form, "dest_ids") if v.isdigit()},
            "facets_shown": _on(form, "facets_shown"),
        }
    )
    raw = {
        key: _text(form, key)
        for key in ("min_price_cents", "max_price_cents", "seller_min_age_days", "deal_only_pct")
    }
    # Shown again as typed when they hold a number; otherwise the model says what is wrong.
    for key in ("min_price_cents", "max_price_cents"):
        try:
            values[key] = validation.parse_price_cents(raw[key] or None, field=key)
        except validation.InvalidInputError:
            values[key] = None
    for key in ("seller_min_age_days", "deal_only_pct"):
        values[key] = _int(raw[key])
    return values, raw


def _scope(raw: str) -> str:
    return "title_description" if raw == "title_description" else "title"


def _ai_mode(raw: str) -> str:
    return raw if raw in {"off", "annotate", "gate"} else "off"


def spec_from_fields(values: Mapping[str, Any], base: SearchSpec | None = None) -> SearchSpec:
    """The request the "what" fields describe. Raises InvalidInputError for the postcode.

    `base` is the search being edited: whatever its link held that the fields cannot show
    (several subcategories, filters by name, ranges, a seller) is kept.
    """
    site: SiteKey = values["site"]
    postcode = values["postcode"]
    if postcode:
        normalised = parse_postcode(postcode, site)
        if normalised is None:
            raise validation.InvalidInputError("postcode", "not a postcode")
        postcode = normalised
    l1 = values["l1_category_id"]
    l2 = values["l2_category_id"]
    km = values["distance_km"]
    fields: dict[str, Any] = {
        "site": site,
        "query": values["query"] or None,
        "l1_category_id": l1,
        "attributes_by_id": tuple(sorted(values["attr_ids"])) if l1 else (),
        "postcode": postcode or None,
        "distance_m": km * 1000 if km and postcode else None,
        "l2_category_ids": (l2,) if l1 and l2 else (),
    }
    if base is None or base.site != site or base.l1_category_id != l1:
        return SearchSpec(**fields)
    # One subcategory shows here; a link may have chosen several, which stay while the
    # first of them is still picked.
    if l2 is not None and l2 in base.l2_category_ids:
        fields["l2_category_ids"] = base.l2_category_ids
    # The category's filters only show when Marktplaats could be asked for them; without
    # them on the page, nothing was unticked.
    if not values.get("facets_shown"):
        fields["attributes_by_id"] = base.attributes_by_id
    # A price the link asked for shows in the price fields (from_search), so those fields
    # now say what to ask: raising the maximum there must reach Marktplaats too.
    if any(entry.startswith(_PRICE_RANGE) for entry in base.ranges):
        fields["ranges"] = _with_price(
            base.ranges, values.get("min_price_cents"), values.get("max_price_cents")
        )
    return base.model_copy(update=fields)


def _with_price(ranges: tuple[str, ...], low: int | None, high: int | None) -> tuple[str, ...]:
    """`ranges` with the price range in its place set to low..high, or dropped for none."""
    price = (
        f"{_PRICE_RANGE}{'null' if low is None else low}:{'null' if high is None else high}"
        if low is not None or high is not None
        else None
    )
    changed = [price if entry.startswith(_PRICE_RANGE) else entry for entry in ranges]
    return tuple(entry for entry in changed if entry is not None)


def require_something(spec: SearchSpec) -> None:
    """Marktplaats refuses a search with neither words nor a category, so we do first."""
    if not spec.query and spec.l1_category_id is None and not spec.seller_ids:
        raise InvalidSearchError("no words and no category", reason="no_words_or_category")


def filters(values: Mapping[str, Any], raw: Mapping[str, str]) -> SearchFilters:
    """The search's own checks. Raises InvalidInputError naming the field."""
    return checked(
        SearchFilters,
        {
            "include_terms": values["include_terms"],
            "include_scope": values["include_scope"],
            "exclude_terms": values["exclude_terms"],
            "exclude_scope": values["exclude_scope"],
            "regex": values["regex"] or None,
            "min_price_cents": raw.get("min_price_cents") or None,
            "max_price_cents": raw.get("max_price_cents") or None,
            "price_types": values["price_types"],
            **{key: values[key] for key in _SWITCHES},
            "seller_min_age_days": raw.get("seller_min_age_days") or None,
            "deal_only_pct": raw.get("deal_only_pct") or None,
            "quiet_start": values["quiet_start"],
            "quiet_end": values["quiet_end"],
            "quiet_mode": values["quiet_mode"],
        },
    )


def draft(
    values: Mapping[str, Any],
    raw: Mapping[str, str],
    spec: SearchSpec,
    source_url: str,
    *,
    fallback_name: str,
    color: str | None = None,
) -> SearchDraft:
    """The whole search. `color` is the stored one when the form picked none."""
    return checked(
        SearchDraft,
        {
            "name": values["name"] or fallback_name,
            "source_url": source_url,
            "spec": spec,
            "interval_s": values["interval_s"],
            "filters": filters(values, raw),
            "color": views.color_hex(values["color"]) or color,
            "notes": values["notes"],
            "tags": values["tags"],
            "ai_wish": values["ai_wish"],
            "ai_mode": values["ai_mode"],
            "ai_photos": values["ai_photos"],
        },
    )


def default_name(spec: SearchSpec) -> str:
    """A name when none was typed: the words, else the category."""
    if spec.query:
        return spec.query[:1].upper() + spec.query[1:]
    for category_id in (*spec.l2_category_ids, spec.l1_category_id):
        if category_id is not None and (found := taxonomy.category(spec.site, category_id)):
            return found.short_name
    return "Marktplaats"


def link_of(spec: SearchSpec) -> str:
    return search_url(spec)


# --- Saying what is wrong, in the reader's words ---------------------------------------

# English model messages, recognised by a phrase, and the catalog key that says them.
_MESSAGES: Final[tuple[tuple[str, str], ...]] = (
    ("interval", "web.editor.error.interval"),
    ("once a day", "web.editor.error.interval"),
    ("Pick a distance", "web.editor.error.distance"),
    ("above the maximum", "web.editor.error.min_above_max"),
    ("is not a price", "web.editor.error.price"),
    ("cannot be negative", "web.editor.error.negative"),
    ("too large", "web.editor.error.too_large"),
    ("both a start and an end", "web.editor.error.quiet_both"),
    ("different time", "web.editor.error.quiet_same"),
    ("is not a time", "web.editor.error.time"),
    ("Describe what you are looking for", "web.editor.error.wish_needed"),
    ("Keep this under", "web.editor.error.too_long"),
    ("Keep the name under", "web.editor.error.too_long"),
    ("too long for a keyword", "web.editor.error.word_long"),
    ("keywords", "web.editor.error.too_many_words"),
    ("percentage", "web.editor.error.percent"),
    ("not a whole number", "web.editor.error.whole_number"),
    ("not a postcode", "web.editor.error.postcode"),
)
_REGEX: Final = re.compile(r"regex|pattern|expression", re.IGNORECASE)


def message(error: validation.InvalidInputError, language: Language) -> str:
    """An InvalidInputError's sentence in the reader's language."""
    if error.field == "regex" or _REGEX.search(error.message):
        return t("web.editor.error.regex", language)
    for phrase, key in _MESSAGES:
        if phrase in error.message:
            return t(key, language)
    return error.message


def field_of(error: validation.InvalidInputError) -> str:
    """The form field an error belongs to (the model calls some differently)."""
    match error.field:
        case "interval":
            return "interval_s"
        case "source_url" | "spec":
            return ""
        case name:
            return name.rsplit(".", 1)[-1]


def link_message(error: InvalidSearchError, language: Language) -> str:
    """Why a pasted link or a search does not work, in the reader's words."""
    return t(f"web.link.{error.reason}", language)
