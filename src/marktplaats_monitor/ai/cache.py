"""Remembering verdicts, so a listing is judged once per wish and model.

The same listing comes back often: on two searches with the same wish, after a restart, or
when someone presses "AI verdict" on an alert that already has one. Each repeat would cost
a call and four seconds.

The key holds everything that changes the answer: the listing (by dedup key, so 2dehands
and 2ememain share), the wish (hashed after normalising case and spacing), the model,
whether photos were looked at, and the output language.

`MemoryVerdictStore` is the default and what tests use; the database keeps verdicts across
restarts by implementing `VerdictStore` over its `ai_verdicts` table.
"""

from __future__ import annotations

import hashlib
from collections import OrderedDict
from typing import NamedTuple, Protocol

from marktplaats_monitor.ai.judge import Verdict

DEFAULT_CAPACITY = 2048


def wish_hash(wish: str) -> str:
    """A short fingerprint of a wish that ignores case and spacing edits."""
    normal = " ".join(wish.casefold().split())
    return hashlib.sha256(normal.encode()).hexdigest()[:16]


class CacheKey(NamedTuple):
    dedup_key: str
    wish_hash: str
    model: str
    photos: bool
    language: str

    def as_str(self) -> str:
        """One string for stores that key on a single column."""
        return "|".join(
            (self.dedup_key, self.wish_hash, self.model, "p" if self.photos else "t", self.language)
        )


def cache_key(dedup_key: str, wish: str, model: str, *, photos: bool, language: str) -> CacheKey:
    return CacheKey(dedup_key, wish_hash(wish), model, photos, language)


class VerdictStore(Protocol):
    """Where verdicts are kept. The database implements this for persistence."""

    async def get(self, key: CacheKey) -> Verdict | None: ...

    async def put(self, key: CacheKey, verdict: Verdict) -> None: ...


class MemoryVerdictStore:
    """The most recent verdicts in memory, oldest dropped first."""

    def __init__(self, capacity: int = DEFAULT_CAPACITY) -> None:
        self._capacity = capacity
        self._items: OrderedDict[CacheKey, Verdict] = OrderedDict()

    async def get(self, key: CacheKey) -> Verdict | None:
        verdict = self._items.get(key)
        if verdict is not None:
            self._items.move_to_end(key)
        return verdict

    async def put(self, key: CacheKey, verdict: Verdict) -> None:
        self._items[key] = verdict
        self._items.move_to_end(key)
        while len(self._items) > self._capacity:
            self._items.popitem(last=False)
