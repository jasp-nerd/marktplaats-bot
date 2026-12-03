"""Word matching: must-include and exclude words, and the title pattern.

Ported from vinted-bot, where it was tuned on a few thousand real titles. Text is folded
first (case, accents and curly quotes never matter), must-include words match the start of
a word ("fiets" finds "fietsen", "Fietsenstalling" too, which is why quotes exist), and
exclude words match whole words only ("art" never excludes "smartphone" or "party").
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from marktplaats_monitor.marktplaats.models import Listing
from marktplaats_monitor.rules import Scope, SearchFilters
from marktplaats_monitor.validation import TITLE_REGEX_FLAGS, fold

# Straight and typographic double quotes: phones type the second kind.
_QUOTES = '"\u201c\u201d\u201e'


def word_pattern(term: str, *, prefix: bool = False) -> re.Pattern[str] | None:
    """Match a word or phrase starting at a word boundary.

    With `prefix` it matches the start of a word; without it, only the whole word. A
    trailing * asks for a prefix match and quotes ("fiets") for the whole word, whatever
    the default.
    """
    folded = fold(term.strip())
    if len(folded) > 1 and folded[0] in _QUOTES and folded[-1] in _QUOTES:
        folded, prefix = folded[1:-1].strip(), False
    if folded.endswith("*"):
        folded, prefix = folded.rstrip("*").strip(), True
    if not folded:
        return None
    tail = "" if prefix else r"(?!\w)"
    return re.compile(rf"(?<!\w){re.escape(folded)}{tail}")


@dataclass(frozen=True, slots=True)
class TextMiss:
    """Why a listing's words were not right: which rule, and the word it was about."""

    reason: str
    word: str


class TextRules:
    """A search's word rules, compiled once per check rather than once per listing."""

    def __init__(self, filters: SearchFilters) -> None:
        self._include_scope = filters.include_scope
        self._exclude_scope = filters.exclude_scope
        self._exclude = [
            (word, pattern)
            for word in filters.exclude_terms
            if (pattern := word_pattern(word)) is not None
        ]
        # Each term is a list of alternatives, any one of which satisfies it.
        self._include = [
            (term, patterns)
            for term in filters.include_terms
            if (patterns := [p for alt in term.split("|") if (p := word_pattern(alt, prefix=True))])
        ]
        self._regex_source = filters.regex
        self._regex = re.compile(filters.regex, TITLE_REGEX_FLAGS) if filters.regex else None

    def check(self, listing: Listing) -> TextMiss | None:
        """The first word rule this listing breaks, or None."""
        for word, pattern in self._exclude:
            if pattern.search(_text(listing, self._exclude_scope)):
                return TextMiss("excluded_word", word)
        for term, alternatives in self._include:
            text = _text(listing, self._include_scope)
            if not any(pattern.search(text) for pattern in alternatives):
                return TextMiss("missing_word", term)
        if self._regex is not None and self._regex_source and not self._regex.search(listing.title):
            return TextMiss("regex", self._regex_source)
        return None


def _text(listing: Listing, scope: Scope) -> str:
    if scope == "title":
        return fold(listing.title)
    return fold(f"{listing.title}\n{listing.description or ''}")
