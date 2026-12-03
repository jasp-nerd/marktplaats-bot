"""Getting people onto new versions: updating by itself on new installs, a status alert per
release, and a version check that scripts and AI agents can read."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from marktplaats_monitor import __version__, cli
from marktplaats_monitor.db import Database, Repo, apply_pending
from marktplaats_monitor.engine.update.detect import Install, InstallKind
from marktplaats_monitor.engine.update.releases import (
    LATEST_KEY,
    announce_new_version,
    update_facts,
)
from marktplaats_monitor.engine.update.schedule import default_for_new_install
from marktplaats_monitor.i18n import Language
from marktplaats_monitor.marktplaats.urls import SearchSpec
from marktplaats_monitor.rules import SearchDraft

UNATTENDED = Install(kind=InstallKind.UV_TOOL, supervisor="launchd", tool=Path("/usr/bin/uv"))
BY_HAND = Install(kind=InstallKind.PIPX, supervisor=None, tool=Path("/usr/bin/pipx"))
DOCKER = Install(kind=InstallKind.DOCKER, supervisor=None)
NEWER = "99.0.0"


async def _add_search(repo: Repo) -> None:
    await repo.searches.add(
        SearchDraft(
            name="Fietsen",
            source_url="https://www.marktplaats.nl/q/fiets/",
            spec=SearchSpec(query="fiets"),
        )
    )


async def _auto_update(repo: Repo) -> bool:
    return (await repo.settings.get()).auto_update


# --- Updating by itself -----------------------------------------------------------------


async def test_a_new_install_from_the_installers_updates_itself(repo: Repo) -> None:
    await default_for_new_install(repo, UNATTENDED)

    assert await _auto_update(repo)


async def test_an_existing_install_keeps_what_it_had(repo: Repo) -> None:
    await _add_search(repo)

    await default_for_new_install(repo, UNATTENDED)

    assert not await _auto_update(repo)


async def test_switching_it_off_on_a_new_install_sticks(repo: Repo) -> None:
    await default_for_new_install(repo, UNATTENDED)
    await repo.settings.update(auto_update=False)

    await default_for_new_install(repo, UNATTENDED)

    assert not await _auto_update(repo)


async def test_a_copy_that_cannot_restart_itself_is_left_alone(repo: Repo) -> None:
    await default_for_new_install(repo, BY_HAND)

    assert not await _auto_update(repo)


@pytest.mark.parametrize(
    ("language", "words"),
    [("nl", "app-winkel van je NAS"), ("en", "NAS's app store"), ("fr", "boutique")],
)
def test_the_docker_hint_names_the_nas_app_store_in_every_language(
    language: Language, words: str
) -> None:
    assert words in DOCKER.manual_hint(language)


# --- The status alert -------------------------------------------------------------------


class Notices:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def __call__(self, message: str) -> None:
        self.sent.append(message)


async def test_a_new_release_is_announced_once_with_how_to_install_it(repo: Repo) -> None:
    notices = Notices()
    await repo.state.set(LATEST_KEY, NEWER)
    await repo.settings.update(language="en")

    await announce_new_version(repo, BY_HAND, notices)
    await announce_new_version(repo, BY_HAND, notices)

    assert len(notices.sent) == 1
    assert f"marktplaats-monitor {NEWER} is out" in notices.sent[0]
    assert "Update now" in notices.sent[0]
    assert f"/releases/tag/v{NEWER}" in notices.sent[0]


@pytest.mark.parametrize(
    ("install", "auto", "says"),
    [
        (UNATTENDED, True, "installs itself tonight"),
        (UNATTENDED, False, "click Update now"),
        (DOCKER, False, "docker compose pull"),
    ],
)
async def test_the_alert_says_how_this_copy_gets_it(
    repo: Repo, install: Install, auto: bool, says: str
) -> None:
    notices = Notices()
    await repo.state.set(LATEST_KEY, NEWER)
    await repo.settings.update(auto_update=auto, language="en")

    await announce_new_version(repo, install, notices)

    assert says in notices.sent[0]


async def test_the_alert_is_in_the_apps_language(repo: Repo) -> None:
    notices = Notices()
    await repo.state.set(LATEST_KEY, NEWER)

    await announce_new_version(repo, BY_HAND, notices)

    assert f"Versie {NEWER} van marktplaats-monitor is uit." in notices.sent[0]
    assert "Nu bijwerken" in notices.sent[0]


async def test_nothing_is_announced_when_up_to_date(repo: Repo) -> None:
    notices = Notices()
    await repo.state.set(LATEST_KEY, __version__)

    await announce_new_version(repo, BY_HAND, notices)

    assert notices.sent == []


# --- For scripts and agents -------------------------------------------------------------


async def _behind(db_path: Path) -> None:
    async with Database(db_path) as db:
        await apply_pending(db)
        await Repo(db).state.set(LATEST_KEY, NEWER)


def test_version_says_when_a_newer_one_is_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Run as the CLI runs it: no event loop yet, so --version starts its own."""
    db_path = tmp_path / "app.db"
    asyncio.run(_behind(db_path))
    capsys.readouterr()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MARKTPLAATS_MONITOR_DB_PATH", str(db_path))

    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["--version"])

    printed = capsys.readouterr().out.splitlines()
    assert printed[0] == f"marktplaats-monitor {__version__}"
    assert printed[1].startswith(f"Version {NEWER} is out.")


def test_version_alone_without_a_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MARKTPLAATS_MONITOR_DB_PATH", str(tmp_path / "missing.db"))

    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["--version"])

    assert capsys.readouterr().out == f"marktplaats-monitor {__version__}\n"
    assert not (tmp_path / "missing.db").exists()


async def test_update_facts_for_the_health_endpoint(repo: Repo) -> None:
    await repo.state.set(LATEST_KEY, NEWER)

    facts = await update_facts(repo, BY_HAND)

    assert facts == {
        "version": __version__,
        "latest_version": NEWER,
        "update_available": True,
        "how_to_update": "Open the dashboard and click Update now.",
    }
