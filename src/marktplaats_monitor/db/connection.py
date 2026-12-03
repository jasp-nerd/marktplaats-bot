"""SQLite connection handling.

Two connections: one that writes, with writes serialised behind a lock, and one that only
reads. One writer by design keeps the concurrency story something you can hold in your head;
the separate reader is what keeps a read from another coroutine from seeing a transaction
that is still half-way through (WAL gives every read the last committed state).

Transactions start with BEGIN IMMEDIATE, taking the write lock in SQLite up front: a
transaction that reads first and upgrades later can fail half-way with "database is
locked" when the CLI writes at the same moment.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from types import TracebackType
from typing import Any, Self

import aiosqlite

# Positional (?) or named (:name) parameters, as sqlite3 takes them.
Params = Sequence[Any] | Mapping[str, Any]

_PRAGMAS = (
    # WAL lets the dashboard read while the engine writes.
    "PRAGMA journal_mode=WAL",
    "PRAGMA synchronous=NORMAL",
    "PRAGMA foreign_keys=ON",
    # Long enough to ride out a backup tool or the CLI writing while the app runs. Past
    # it, callers get "database is locked" and the background loops log it and carry on.
    "PRAGMA busy_timeout=15000",
)


class Database:
    """A writer and a reader over one SQLite file."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._writer: aiosqlite.Connection | None = None
        self._reader: aiosqlite.Connection | None = None
        self._write_lock = asyncio.Lock()

    @property
    def path(self) -> Path:
        return self._path

    async def connect(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        # isolation_level=None: no implicit transactions, so BEGIN IMMEDIATE is ours to say.
        self._writer = await self._open(isolation_level=None)
        self._reader = await self._open(isolation_level=None)
        await self._reader.execute("PRAGMA query_only=ON")

    async def _open(self, *, isolation_level: str | None) -> aiosqlite.Connection:
        conn = await aiosqlite.connect(self._path, isolation_level=isolation_level)
        conn.row_factory = aiosqlite.Row
        for pragma in _PRAGMAS:
            await conn.execute(pragma)
        return conn

    async def close(self) -> None:
        for conn in (self._reader, self._writer):
            if conn is not None:
                await conn.close()
        self._reader = self._writer = None

    async def __aenter__(self) -> Self:
        await self.connect()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()

    async def backup_to(self, target: Path) -> None:
        """Write a consistent copy of the whole database to `target`.

        SQLite's online backup reads through the writer, so the copy includes what is
        still in the write-ahead log; writes wait for it rather than tearing it.
        """
        async with self._write_lock, aiosqlite.connect(target) as copy:
            await self._live.backup(copy)

    @property
    def _live(self) -> aiosqlite.Connection:
        if self._writer is None:
            raise RuntimeError("Database.connect() was never awaited")
        return self._writer

    @property
    def _read(self) -> aiosqlite.Connection:
        if self._reader is None:
            raise RuntimeError("Database.connect() was never awaited")
        return self._reader

    # --- Reads (the reader connection; never sees an unfinished transaction) -----------

    async def fetch_one(self, sql: str, params: Params = ()) -> aiosqlite.Row | None:
        async with self._read.execute(sql, params) as cursor:
            return await cursor.fetchone()

    async def fetch_all(self, sql: str, params: Params = ()) -> list[aiosqlite.Row]:
        async with self._read.execute(sql, params) as cursor:
            return list(await cursor.fetchall())

    async def fetch_value(self, sql: str, params: Params = ()) -> Any:
        row = await self.fetch_one(sql, params)
        return None if row is None else row[0]

    # --- Writes (serialised) ----------------------------------------------------------

    async def execute(self, sql: str, params: Params = ()) -> int:
        """Run one statement, committed on its own. Returns the number of rows it changed."""
        async with self._write_lock:
            cursor = await self._live.execute(sql, params)
            return cursor.rowcount if cursor.rowcount != -1 else 0

    async def insert(self, sql: str, params: Params = ()) -> int:
        """Insert one row and return its id."""
        async with self._write_lock:
            cursor = await self._live.execute(sql, params)
            return cursor.lastrowid or 0

    async def execute_many(self, sql: str, rows: Iterable[Sequence[Any]]) -> None:
        async with self.transaction() as conn:
            await conn.executemany(sql, rows)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        """Run several statements atomically.

        Recording a find and queueing its alerts has to be all-or-nothing; otherwise a
        crash mid-write either drops the alert or replays it.
        """
        async with self._write_lock:
            await self._live.execute("BEGIN IMMEDIATE")
            try:
                yield self._live
            except BaseException:
                await self._live.execute("ROLLBACK")
                raise
            await self._live.execute("COMMIT")

    @asynccontextmanager
    async def exclusive(self) -> AsyncIterator[aiosqlite.Connection]:
        """The writer with the lock held and no transaction started, for the migration
        runner, whose scripts say BEGIN themselves."""
        async with self._write_lock:
            yield self._live
