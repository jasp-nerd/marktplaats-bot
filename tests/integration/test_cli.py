"""The command line's commands, parsed the way a person types them, against a throwaway
database. They call the command handlers rather than `main`, which also configures
logging for the whole process and would leave every later test writing to a closed stream.

Marktplaats is never asked: the client is built on a scripted transport.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from marktplaats_monitor import cli
from marktplaats_monitor.cli import admin, searches
from marktplaats_monitor.config import Settings
from marktplaats_monitor.db import Database, Repo, apply_pending
from marktplaats_monitor.db.models import Decision, Search
from marktplaats_monitor.marktplaats.client import MarktplaatsClient
from marktplaats_monitor.marktplaats.transport import Response, TransportError
from tests.conftest import ScriptedTransport
from tests.fakes import listing

URL = "https://www.marktplaats.nl/q/racefiets/"
FIXTURES = Path(__file__).parent.parent / "fixtures" / "marktplaats"


@pytest.fixture
def db_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "cli.db"
    monkeypatch.setenv("MARKTPLAATS_MONITOR_DB_PATH", str(path))
    return path


@pytest.fixture
def transport(monkeypatch: pytest.MonkeyPatch) -> ScriptedTransport:
    """What the commands talk to instead of Marktplaats. Unscripted, every request fails
    as a network error would, so links are read offline."""
    scripted = ScriptedTransport()

    def build(settings: Settings) -> tuple[MarktplaatsClient, ScriptedTransport]:
        del settings
        return MarktplaatsClient(scripted, requests_per_s=1000), scripted

    monkeypatch.setattr(searches, "build_client", build)
    return scripted


def offline(transport: ScriptedTransport) -> None:
    transport.queue(TransportError("no network in tests"))


def run(*argv: str) -> int:
    args = cli.build_parser().parse_args(argv)
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    group = admin if args.command in admin.COMMANDS else searches
    code: int = asyncio.run(group.run(settings, args))
    return code


def stored(path: Path) -> list[Search]:
    async def read() -> list[Search]:
        async with Database(path) as db:
            await apply_pending(db)
            return await Repo(db).searches.all()

    return asyncio.run(read())


def watch(transport: ScriptedTransport, *argv: str) -> int:
    offline(transport)
    return run("watch", *argv)


# --- watch -----------------------------------------------------------------------------


def test_watch_takes_the_filters(db_path: Path, transport: ScriptedTransport) -> None:
    code = watch(
        transport,
        URL,
        "--max-price",
        "12,50",
        "--include",
        "gazelle|batavus",
        "--price-type",
        "fixed,bid",
        "--quiet",
        "23:00-07:00",
        "--deal",
        "20",
        "--keep-wanted",
    )

    (search,) = stored(db_path)
    filters = search.filters
    assert code == 0
    assert (search.spec.query, filters.max_price_cents, filters.include_terms) == (
        "racefiets",
        1250,
        ("gazelle|batavus",),
    )
    assert filters.price_types == ("FIXED", "MIN_BID", "FAST_BID")
    assert (filters.quiet_start, filters.quiet_end, filters.deal_only_pct) == (
        "23:00",
        "07:00",
        20,
    )
    assert (filters.skip_wanted, filters.skip_reserved) == (False, True)


def test_watch_refuses_a_broken_regex_without_storing_anything(
    db_path: Path, transport: ScriptedTransport, capsys: pytest.CaptureFixture[str]
) -> None:
    code = run("watch", URL, "--regex", "fiets (")

    assert code == 2
    assert "does not work" in capsys.readouterr().err
    assert stored(db_path) == []
    assert transport.requests == [], "refused before Marktplaats is asked"


def test_watch_refuses_destination_ids_that_are_not_numbers(
    db_path: Path, transport: ScriptedTransport, capsys: pytest.CaptureFixture[str]
) -> None:
    """--to 1,a used to end in a traceback."""
    assert run("watch", URL, "--to", "1,a") == 2
    assert "--to takes destination ids" in capsys.readouterr().err


def test_watch_refuses_a_link_that_is_not_a_search(
    db_path: Path, transport: ScriptedTransport, capsys: pytest.CaptureFixture[str]
) -> None:
    code = watch(transport, "https://www.marktplaats.nl/v/fietsen/m123-gazelle")

    assert code == 2
    assert "That link will not work" in capsys.readouterr().err
    assert stored(db_path) == []


def test_watching_a_link_twice_names_the_search_that_has_it(
    db_path: Path, transport: ScriptedTransport, capsys: pytest.CaptureFixture[str]
) -> None:
    watch(transport, URL, "--name", "Racefiets")

    code = watch(transport, URL)

    assert (code, "“Racefiets”" in capsys.readouterr().err) == (1, True)


def test_a_link_differing_only_in_letter_case_is_a_duplicate(
    db_path: Path, transport: ScriptedTransport
) -> None:
    """Marktplaats' search ignores case, so Racefiets watches the same listings."""
    watch(transport, URL)

    assert watch(transport, URL.replace("racefiets", "Racefiets")) == 1


def test_watch_asks_the_site_how_it_reads_a_link(
    db_path: Path, transport: ScriptedTransport
) -> None:
    """The site's own reading wins: it knows slugs newer than this version."""
    page = '<script id="__NEXT_DATA__" type="application/json">{}</script>'
    transport.queue(Response(status_code=200, text=page, headers={}, url=URL))

    run("watch", URL)

    assert transport.requests[0]["url"] == URL


def test_searches_lists_each_search_with_its_site_and_words(
    db_path: Path, transport: ScriptedTransport, capsys: pytest.CaptureFixture[str]
) -> None:
    watch(transport, URL, "--include", "gazelle", "--max-price", "300")
    capsys.readouterr()

    run("searches")

    listed = capsys.readouterr().out
    assert ("marktplaats.nl" in listed, "gazelle" in listed, "300" in listed) == (True, True, True)


def test_unwatch_removes_a_search(db_path: Path, transport: ScriptedTransport) -> None:
    watch(transport, URL)
    (search,) = stored(db_path)

    assert run("unwatch", str(search.id)) == 0
    assert stored(db_path) == []
    assert run("unwatch", str(search.id)) == 1


# --- check -----------------------------------------------------------------------------


def _search_answer() -> Response:
    recorded = json.loads((FIXTURES / "search_nl_since.json").read_text(encoding="utf-8"))
    body: dict[str, Any] = recorded["body"]
    return Response(status_code=200, text=json.dumps(body), headers=recorded["headers"], url=URL)


def test_check_says_for_each_listing_whether_it_would_be_sent(
    db_path: Path, transport: ScriptedTransport, capsys: pytest.CaptureFixture[str]
) -> None:
    offline(transport)
    transport.queue(_search_answer())

    code = run("check", "--url", URL, "--max-price", "1")

    printed = capsys.readouterr().out
    assert code == 0
    assert "would be sent with these filters" in printed
    assert "skip: " in printed
    assert "above your maximum of €1" in printed


def test_check_explains_a_refusal_without_a_traceback(
    db_path: Path, transport: ScriptedTransport, capsys: pytest.CaptureFixture[str]
) -> None:
    offline(transport)
    transport.queue(Response(status_code=403, text="", headers={}, url=URL))

    code = run("check", "--url", URL)

    assert (code, "turning this address away" in capsys.readouterr().err) == (1, True)


# --- export ----------------------------------------------------------------------------


def test_export_writes_found_listings_as_json(
    db_path: Path, tmp_path: Path, transport: ScriptedTransport
) -> None:
    watch(transport, URL)

    async def find() -> None:
        async with Database(db_path) as db:
            repo = Repo(db)
            (search,) = await repo.searches.all()
            await repo.listings.record_check(
                search,
                [Decision(listing=listing(5, title="Gazelle"), verdict="sent")],
                at=1_780_000_000,
                window_from_ms=None,
            )

    asyncio.run(find())
    out = tmp_path / "found.json"

    assert run("export", "--format", "json", "--output", str(out)) == 0

    assert [row["item_id"] for row in json.loads(out.read_text())] == ["m5"]


def test_export_into_a_reader_that_stops_early_ends_quietly(db_path: Path) -> None:
    """`marktplaats-monitor export | head` ended in a BrokenPipeError traceback.

    A real process, since the fix rewires the process's own standard output.
    """
    command = [sys.executable, "-m", "marktplaats_monitor", "export"]
    env = {**os.environ, "MARKTPLAATS_MONITOR_DB_PATH": str(db_path)}
    with subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env
    ) as export:
        assert export.stdout is not None and export.stderr is not None
        export.stdout.close()  # the reader is gone before anything is written
        errors = export.stderr.read().decode()
        code = export.wait(timeout=60)

    assert (code, "Traceback" in errors) == (0, False)


# --- status, backup and settings -------------------------------------------------------


def test_status_shows_each_search_and_its_interval(
    db_path: Path, transport: ScriptedTransport, capsys: pytest.CaptureFixture[str]
) -> None:
    watch(transport, URL, "--name", "Racefiets", "--every", "5")
    capsys.readouterr()

    assert run("status") == 0

    printed = capsys.readouterr().out
    assert "Racefiets" in printed
    assert "5 s" in printed


def test_a_bad_setting_ends_with_a_sentence_not_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MARKTPLAATS_MONITOR_WEB_PORT", "abc")

    code = cli.main(["status"])

    error = capsys.readouterr().err
    assert (code, "MARKTPLAATS_MONITOR_WEB_PORT is set to 'abc'" in error) == (2, True)


def test_a_backup_holds_what_is_still_in_the_write_ahead_log(
    db_path: Path, tmp_path: Path, transport: ScriptedTransport
) -> None:
    """Copying app.db by hand while the app ran gave an empty database."""
    watch(transport, URL)
    copy = tmp_path / "backup.db"

    async def while_the_app_runs() -> int:
        async with Database(db_path) as running:
            repo = Repo(running)
            (search,) = await repo.searches.all()
            await repo.searches.update(
                search.id, search.draft().model_copy(update={"name": "Kept"})
            )
            settings = Settings(_env_file=None)  # type: ignore[call-arg]
            return await admin.run(settings, cli.build_parser().parse_args(["backup", str(copy)]))

    asyncio.run(while_the_app_runs())

    assert [search.name for search in stored(copy)] == ["Kept"]


def test_a_backup_never_overwrites_a_file(
    db_path: Path, tmp_path: Path, transport: ScriptedTransport
) -> None:
    watch(transport, URL)
    existing = tmp_path / "keep.db"
    existing.write_bytes(b"precious")

    assert run("backup", str(existing)) == 2
    assert existing.read_bytes() == b"precious"


def test_a_backup_to_a_folder_that_cannot_be_written_says_so(
    db_path: Path, tmp_path: Path, transport: ScriptedTransport, capsys: pytest.CaptureFixture[str]
) -> None:
    """It ended in sqlite3.OperationalError's traceback."""
    watch(transport, URL)

    code = run("backup", str(tmp_path / "no-such-folder" / "backup.db"))

    assert (code, "Couldn't write the backup" in capsys.readouterr().err) == (1, True)
