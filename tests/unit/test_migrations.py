"""The schema: created once, upgraded safely, and holding the rules SQLite can hold."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from marktplaats_monitor.db import Database, apply_pending, current_version
from marktplaats_monitor.db.migrations import discover


async def tables(db: Database) -> set[str]:
    rows = await db.fetch_all("SELECT name FROM sqlite_master WHERE type = 'table'")
    return {row["name"] for row in rows}


async def test_a_fresh_database_gets_the_whole_schema(tmp_path: Path) -> None:
    async with Database(tmp_path / "app.db") as db:
        applied = await apply_pending(db)

        assert applied == len(discover()) == await current_version(db)
        assert {
            "searches",
            "search_state",
            "listings",
            "search_listings",
            "outbox",
            "destinations",
            "search_destinations",
            "watches",
            "blocked_sellers",
            "listing_marks",
            "rejections",
            "ai_verdicts",
            "settings",
            "web_sessions",
            "search_daily",
        } <= await tables(db)


async def test_a_second_run_applies_nothing(tmp_path: Path) -> None:
    async with Database(tmp_path / "app.db") as db:
        await apply_pending(db)
        version = await current_version(db)

        assert await apply_pending(db) == 0
        assert await current_version(db) == version


async def test_a_gap_in_numbering_is_refused(tmp_path: Path) -> None:
    migrations = tmp_path / "migrations"
    migrations.mkdir()
    (migrations / "0001_init.sql").write_text("CREATE TABLE a (x INTEGER);")
    (migrations / "0003_later.sql").write_text("CREATE TABLE b (x INTEGER);")

    with pytest.raises(ValueError, match="gap or duplicate"):
        discover(migrations)


async def test_a_database_newer_than_the_code_is_refused(tmp_path: Path) -> None:
    async with Database(tmp_path / "app.db") as db:
        await db.execute("PRAGMA user_version = 99")

        with pytest.raises(RuntimeError, match="newer release"):
            await apply_pending(db)


async def test_an_upgrade_backs_the_database_up_first(tmp_path: Path) -> None:
    migrations = tmp_path / "migrations"
    migrations.mkdir()
    (migrations / "0001_init.sql").write_text("CREATE TABLE a (x INTEGER);")
    async with Database(tmp_path / "app.db") as db:
        await apply_pending(db, migrations)
        await db.execute("INSERT INTO a (x) VALUES (42)")
        (migrations / "0002_more.sql").write_text("ALTER TABLE a ADD COLUMN y TEXT;")

        assert await apply_pending(db, migrations) == 1

    async with Database(tmp_path / "app.db.v1.bak") as backup:
        assert await backup.fetch_value("SELECT x FROM a") == 42


async def test_a_failing_migration_leaves_nothing_half_done(tmp_path: Path) -> None:
    migrations = tmp_path / "migrations"
    migrations.mkdir()
    (migrations / "0001_init.sql").write_text("CREATE TABLE a (x INTEGER);\nCREATE TABLE broken (;")
    async with Database(tmp_path / "app.db") as db:
        with pytest.raises(sqlite3.Error):
            await apply_pending(db, migrations)

        assert await current_version(db) == 0
        assert "a" not in await tables(db)


async def test_foreign_keys_are_on_after_migrating(tmp_path: Path) -> None:
    async with Database(tmp_path / "app.db") as db:
        await apply_pending(db)

        assert await db.fetch_value("PRAGMA foreign_keys") == 1


async def test_the_schema_refuses_an_interval_under_two_seconds(tmp_path: Path) -> None:
    async with Database(tmp_path / "app.db") as db:
        await apply_pending(db)

        with pytest.raises(sqlite3.IntegrityError):
            await db.execute(
                "INSERT INTO searches (name, source_url, site, spec_json, spec_key, "
                "interval_s, created_at, updated_at) VALUES ('x', 'u', 'nl', '{}', 'k', 1, 0, 0)"
            )


async def test_money_is_stored_as_whole_cents(tmp_path: Path) -> None:
    async with Database(tmp_path / "app.db") as db:
        await apply_pending(db)
        columns = await db.fetch_all("PRAGMA table_info(listings)")

        types = {row["name"]: row["type"] for row in columns}
        assert types["price_cents"] == "INTEGER"
