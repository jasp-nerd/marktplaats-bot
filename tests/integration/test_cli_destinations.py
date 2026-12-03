"""Adding destinations from the command line, checked the way the dashboard checks them.

These go through web/destinations.py, so they run once the dashboard and the senders are
on the new database API.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from marktplaats_monitor import cli
from marktplaats_monitor.cli import destinations
from marktplaats_monitor.config import Settings
from marktplaats_monitor.db import Database, Repo, apply_pending


@pytest.fixture
def db_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "cli.db"
    monkeypatch.setenv("MARKTPLAATS_MONITOR_DB_PATH", str(path))
    return path


def run(*argv: str) -> int:
    args = cli.build_parser().parse_args(argv)
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    code: int = asyncio.run(destinations.run(settings, args))
    return code


def stored(path: Path) -> list[dict[str, object]]:
    async def read() -> list[dict[str, object]]:
        async with Database(path) as db:
            await apply_pending(db)
            return [d.config for d in await Repo(db).destinations.all()]

    return asyncio.run(read())


def test_a_discord_destination_that_is_not_a_webhook_link_is_refused(db_path: Path) -> None:
    """It used to be stored, exit 0, and switched off in the background later."""
    assert run("destination", "discord", "notaurl") == 2
    assert stored(db_path) == []


def test_a_full_ntfy_topic_address_is_kept_as_an_address(db_path: Path) -> None:
    """Stored as a topic, it went to ntfy.sh/https://... instead of the person's server."""
    run("destination", "ntfy", "https://ntfy.example.org/deals")

    assert stored(db_path) == [{"url": "https://ntfy.example.org/deals"}]


def test_an_apprise_destination_can_be_added_from_the_command_line(db_path: Path) -> None:
    run("destination", "apprise", "json://localhost/hook")

    assert stored(db_path) == [{"urls": ["json://localhost/hook"]}]


def test_a_telegram_chat_id_must_be_a_number(db_path: Path) -> None:
    assert run("destination", "telegram", "@mychannel") == 2


def test_a_discord_channel_link_is_explained_without_pointing_at_steps_above(
    db_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The dashboard's wording, "follow the steps above", made no sense in a terminal."""
    run("destination", "discord", "https://discord.com/channels/123/456")

    error = capsys.readouterr().err
    assert ("Copy Webhook URL" in error, "above" in error) == (True, False)


def test_an_apprise_address_it_does_not_know_is_refused_in_our_words_only(
    db_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Apprise logged its own line, with the address in it, before the explanation; the
    command line's logging printed it."""
    code = run("destination", "apprise", "nosuchservice://secret-token@host")

    assert (code, "secret-token" in caplog.text) == (2, False)
