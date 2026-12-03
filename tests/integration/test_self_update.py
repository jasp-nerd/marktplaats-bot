"""Installing a release from the app, restarting into it, and doing it unattended.

uv and the environment's Python are stand-in scripts that really run as child processes,
so what is tested is the app's handling of a real command: its output, exit code,
timeout and environment. What they print is what uv and Python print.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from marktplaats_monitor import __version__
from marktplaats_monitor.config import Settings
from marktplaats_monitor.db import Repo
from marktplaats_monitor.db.models import Decision
from marktplaats_monitor.engine.update import schedule
from marktplaats_monitor.engine.update.detect import Install, InstallKind
from marktplaats_monitor.engine.update.releases import LATEST_KEY
from marktplaats_monitor.engine.update.runner import (
    PENDING_KEY,
    Phase,
    Updater,
    UpdateRefusedError,
    finish_pending,
    last_outcome,
)
from marktplaats_monitor.marktplaats.urls import SearchSpec
from marktplaats_monitor.rules import SearchDraft
from tests.fakes import listing

NEWER = "99.0.0"
QUIET = schedule.QUIET_HOUR


def script(path: Path, body: str) -> Path:
    """An executable Python script, standing in for uv or an environment's python."""
    path.write_text(f"#!{sys.executable}\nimport os, sys, time\n{body}\n")
    path.chmod(0o755)
    return path


def fake_uv(tmp_path: Path, *, exit_code: int = 0, sleep_s: float = 0) -> Path:
    """Prints what uv prints, and notes the arguments and tool folder it was given."""
    return script(
        tmp_path / "uv",
        f"open({str(tmp_path / 'uv-call.json')!r}, 'w').write(__import__('json').dumps("
        "{'argv': sys.argv[1:], 'tool_dir': os.environ.get('UV_TOOL_DIR')}))\n"
        f"time.sleep({sleep_s})\n"
        "print('Resolved 40 packages in 812ms')\n"
        f"print('Updated marktplaats-monitor v{__version__} -> v{NEWER}')\n"
        f"sys.exit({exit_code})",
    )


def fake_python(tmp_path: Path, version: str = NEWER) -> Path:
    """The tool environment's interpreter, saying which version is now on disk."""
    return script(tmp_path / "python", f"print({version!r})")


def uv_install(tmp_path: Path, *, supervisor: str | None = "systemd", **kwargs: Any) -> Install:
    # Made only when not given: the stand-ins share their file names.
    if "tool" not in kwargs:
        kwargs["tool"] = fake_uv(tmp_path)
    if "python" not in kwargs:
        kwargs["python"] = fake_python(tmp_path)
    kwargs.setdefault("tool_env", {"UV_TOOL_DIR": str(tmp_path / "tools")})
    return Install(kind=InstallKind.UV_TOOL, supervisor=supervisor, **kwargs)


@pytest.fixture
async def released(repo: Repo) -> Repo:
    """A newer release, as the daily check against GitHub would have stored it."""
    await repo.state.set(LATEST_KEY, NEWER)
    return repo


def updater_for(
    settings: Settings, repo: Repo, install: Install, stop: asyncio.Event | None = None, **kw: Any
) -> Updater:
    kw.setdefault("restart_grace_s", 0)
    return Updater(settings, repo, stop or asyncio.Event(), install, **kw)


async def update(updater: Updater) -> Updater:
    await updater.start()
    await updater.settle()
    return updater


# --- Installing ---------------------------------------------------------------------


async def test_a_supervised_install_upgrades_then_exits_to_be_restarted(
    tmp_path: Path, settings: Settings, released: Repo
) -> None:
    stop = asyncio.Event()

    updater = await update(updater_for(settings, released, uv_install(tmp_path), stop))

    assert (updater.phase, updater.restart_requested, stop.is_set()) == (
        Phase.RESTARTING,
        True,
        True,
    )


async def test_the_upgrade_runs_uv_on_this_copys_tool_folder(
    tmp_path: Path, settings: Settings, released: Repo
) -> None:
    await update(updater_for(settings, released, uv_install(tmp_path)))

    call = json.loads((tmp_path / "uv-call.json").read_text())
    assert call == {
        "argv": ["tool", "upgrade", "marktplaats-monitor", "--no-progress"],
        "tool_dir": str(tmp_path / "tools"),
    }


async def test_what_uv_prints_is_kept_for_the_dashboard(
    tmp_path: Path, settings: Settings, released: Repo
) -> None:
    updater = await update(updater_for(settings, released, uv_install(tmp_path)))

    assert (
        f"Updated marktplaats-monitor v{__version__} -> v{NEWER}" in updater.status("en")["output"]
    )


async def test_a_note_is_left_for_the_next_start(
    tmp_path: Path, settings: Settings, released: Repo
) -> None:
    await update(updater_for(settings, released, uv_install(tmp_path)))

    note = json.loads(await released.state.get(PENDING_KEY) or "{}")
    assert (note["from"], note["to"], note["automatic"]) == (__version__, NEWER, False)


async def test_without_a_supervisor_it_installs_and_says_how_to_restart(
    tmp_path: Path, settings: Settings, released: Repo
) -> None:
    stop = asyncio.Event()

    updater = await update(
        updater_for(settings, released, uv_install(tmp_path, supervisor=None), stop)
    )

    assert (updater.phase, stop.is_set()) == (Phase.INSTALLED, False)
    assert "marktplaats-monitor run" in updater.status("en")["message"]


async def test_a_failing_upgrade_keeps_the_app_running_and_says_so(
    tmp_path: Path, settings: Settings, released: Repo
) -> None:
    stop = asyncio.Event()
    install = uv_install(tmp_path, tool=fake_uv(tmp_path, exit_code=2))

    updater = await update(updater_for(settings, released, install, stop))

    assert (updater.phase, stop.is_set()) == (Phase.FAILED, False)
    assert "keeps running" in updater.status("en")["message"]


async def test_a_failure_is_recorded_for_the_settings_page(
    tmp_path: Path, settings: Settings, released: Repo
) -> None:
    install = uv_install(tmp_path, tool=fake_uv(tmp_path, exit_code=2))

    await update(updater_for(settings, released, install))

    outcome = await last_outcome(released)
    assert outcome is not None
    assert not outcome.ok


async def test_an_upgrade_that_hangs_is_stopped(
    tmp_path: Path, settings: Settings, released: Repo
) -> None:
    install = uv_install(tmp_path, tool=fake_uv(tmp_path, sleep_s=30))

    updater = await update(updater_for(settings, released, install, command_timeout_s=0.5))

    assert updater.phase is Phase.FAILED
    assert "took longer" in updater.status("en")["message"]


async def test_no_restart_when_nothing_newer_landed(
    tmp_path: Path, settings: Settings, released: Repo
) -> None:
    """uv succeeding with nothing to do, e.g. PyPI a few minutes behind GitHub."""
    stop = asyncio.Event()
    install = uv_install(tmp_path, python=fake_python(tmp_path, __version__))

    updater = await update(updater_for(settings, released, install, stop))

    assert (updater.phase, stop.is_set()) == (Phase.FAILED, False)


async def test_never_restarts_into_an_older_version(
    tmp_path: Path, settings: Settings, released: Repo
) -> None:
    stop = asyncio.Event()
    install = uv_install(tmp_path, python=fake_python(tmp_path, "0.0.1"))

    await update(updater_for(settings, released, install, stop))

    assert not stop.is_set()


async def test_pipx_installs_upgrade_with_pipx(
    tmp_path: Path, settings: Settings, released: Repo
) -> None:
    install = Install(
        kind=InstallKind.PIPX,
        supervisor="systemd",
        tool=fake_uv(tmp_path),
        python=fake_python(tmp_path),
    )

    await update(updater_for(settings, released, install))

    assert json.loads((tmp_path / "uv-call.json").read_text())["argv"] == [
        "upgrade",
        "marktplaats-monitor",
    ]


async def test_the_windows_launcher_does_the_upgrade_after_the_app_exits(
    tmp_path: Path, settings: Settings, released: Repo
) -> None:
    """A running program's files are locked on Windows, so the app only steps aside."""
    install = Install(kind=InstallKind.UV_TOOL, supervisor="windows-launcher", windows=True)

    updater = await update(updater_for(settings, released, install))

    assert (updater.restart_requested, (tmp_path / "uv-call.json").exists()) == (True, False)


# --- Refusing ---------------------------------------------------------------------------


async def test_nothing_is_installed_without_a_newer_release(
    tmp_path: Path, settings: Settings, repo: Repo
) -> None:
    await repo.state.set(LATEST_KEY, __version__)

    with pytest.raises(UpdateRefusedError) as refused:
        await updater_for(settings, repo, uv_install(tmp_path)).start()
    assert "no newer release" in refused.value.note.text("en")


async def test_docker_never_updates_itself(settings: Settings, released: Repo) -> None:
    install = Install(kind=InstallKind.DOCKER, supervisor=None)

    with pytest.raises(UpdateRefusedError) as refused:
        await updater_for(settings, released, install).start()
    assert "docker compose pull" in refused.value.note.text("en")


async def test_one_update_at_a_time(tmp_path: Path, settings: Settings, released: Repo) -> None:
    install = uv_install(tmp_path, tool=fake_uv(tmp_path, sleep_s=0.5))
    updater = updater_for(settings, released, install)
    await updater.start()

    with pytest.raises(UpdateRefusedError) as refused:
        await updater.start()
    await updater.settle()
    assert "already under way" in refused.value.note.text("en")


async def test_a_failed_update_can_be_tried_again(
    tmp_path: Path, settings: Settings, released: Repo
) -> None:
    updater = updater_for(
        settings, released, uv_install(tmp_path, tool=fake_uv(tmp_path, exit_code=1))
    )
    await update(updater)
    updater.install = uv_install(tmp_path)

    await update(updater)

    assert updater.phase is Phase.RESTARTING


# --- After the restart ----------------------------------------------------------------


class Announcements:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def __call__(self, message: str) -> None:
        self.sent.append(message)


async def leave_note(repo: Repo, *, before: str, automatic: bool) -> None:
    note = {"from": before, "to": __version__, "automatic": automatic, "at": 1}
    await repo.state.set(PENDING_KEY, json.dumps(note))


async def test_an_automatic_update_tells_the_status_destinations(repo: Repo) -> None:
    await leave_note(repo, before="0.1.0", automatic=True)
    announce = Announcements()

    await finish_pending(repo, announce, "en")

    assert len(announce.sent) == 1
    assert f"updated itself to version {__version__}" in announce.sent[0]


async def test_an_update_someone_clicked_is_not_announced(repo: Repo) -> None:
    await leave_note(repo, before="0.1.0", automatic=False)
    announce = Announcements()

    await finish_pending(repo, announce, "en")

    assert announce.sent == []


async def test_a_successful_update_is_recorded(repo: Repo) -> None:
    await leave_note(repo, before="0.1.0", automatic=False)

    await finish_pending(repo, Announcements(), "en")

    outcome = await last_outcome(repo)
    assert outcome is not None
    assert (outcome.ok, outcome.as_dict("en")["message"]) == (
        True,
        f"Updated from 0.1.0 to {__version__}.",
    )


async def test_the_outcome_is_told_in_the_readers_language(repo: Repo) -> None:
    await leave_note(repo, before="0.1.0", automatic=False)

    await finish_pending(repo, Announcements(), "en")

    outcome = await last_outcome(repo)
    assert outcome is not None
    assert outcome.as_dict("nl")["message"] == f"Bijgewerkt van 0.1.0 naar {__version__}."


async def test_an_automatic_update_is_announced_in_the_apps_language(repo: Repo) -> None:
    await leave_note(repo, before="0.1.0", automatic=True)
    announce = Announcements()

    await finish_pending(repo, announce, "nl")

    assert f"heeft zichzelf bijgewerkt naar versie {__version__}" in announce.sent[0]


async def test_coming_back_on_the_same_version_is_a_failed_update(repo: Repo) -> None:
    """What a failed upgrade by the Windows launcher looks like from inside the app."""
    await leave_note(repo, before=__version__, automatic=True)
    announce = Announcements()

    await finish_pending(repo, announce, "en")

    outcome = await last_outcome(repo)
    assert outcome is not None
    assert (outcome.ok, announce.sent) == (False, [])


async def test_the_note_is_read_once(repo: Repo) -> None:
    await leave_note(repo, before="0.1.0", automatic=True)
    announce = Announcements()

    await finish_pending(repo, announce, "en")
    await finish_pending(repo, announce, "en")

    assert len(announce.sent) == 1


# --- Unattended -------------------------------------------------------------------------

AT_FOUR = datetime(2026, 10, 30, 4, 20, tzinfo=UTC)


@pytest.fixture
async def opted_in(released: Repo) -> Repo:
    await released.settings.update(auto_update=True)
    await released.settings.update(timezone="UTC")
    return released


async def test_it_updates_itself_in_the_quiet_hour(
    tmp_path: Path, settings: Settings, opted_in: Repo
) -> None:
    updater = updater_for(settings, opted_in, uv_install(tmp_path))

    started = await schedule.maybe_update(updater, AT_FOUR)
    await updater.settle()

    assert (started, updater.restart_requested) == (True, True)


async def test_the_note_marks_the_update_as_automatic(
    tmp_path: Path, settings: Settings, opted_in: Repo
) -> None:
    updater = updater_for(settings, opted_in, uv_install(tmp_path))

    await schedule.maybe_update(updater, AT_FOUR)
    await updater.settle()

    assert json.loads(await opted_in.state.get(PENDING_KEY) or "{}")["automatic"]


async def test_automatic_updates_are_off_unless_switched_on(
    tmp_path: Path, settings: Settings, released: Repo
) -> None:
    await released.settings.update(timezone="UTC")

    updater = updater_for(settings, released, uv_install(tmp_path))

    assert not await schedule.maybe_update(updater, AT_FOUR)


async def test_not_outside_the_quiet_hour(
    tmp_path: Path, settings: Settings, opted_in: Repo
) -> None:
    updater = updater_for(settings, opted_in, uv_install(tmp_path))

    assert not await schedule.maybe_update(updater, AT_FOUR.replace(hour=14))


async def test_the_quiet_hour_is_on_the_apps_own_clock(
    tmp_path: Path, settings: Settings, opted_in: Repo
) -> None:
    """04:20 in Amsterdam (winter time) is 03:20 in UTC."""
    await opted_in.settings.update(timezone="Europe/Amsterdam")
    updater = updater_for(settings, opted_in, uv_install(tmp_path))

    assert await schedule.maybe_update(updater, datetime(2026, 11, 2, 3, 20, tzinfo=UTC))
    await updater.settle()


async def queue_an_alert(repo: Repo) -> None:
    await repo.destinations.add(
        kind="webhook", name="hook", config={"url": "https://example.test/hook"}
    )
    search_id = await repo.searches.add(
        SearchDraft(
            name="x", source_url="https://www.marktplaats.nl/q/x/", spec=SearchSpec(query="x")
        )
    )
    search = await repo.searches.get(search_id)
    assert search is not None
    await repo.listings.record_check(
        search,
        [Decision(listing=listing(1), verdict="sent")],
        at=int(time.time()),
        window_from_ms=None,
    )


async def test_not_while_an_alert_is_on_its_way_out(
    tmp_path: Path, settings: Settings, opted_in: Repo
) -> None:
    await queue_an_alert(opted_in)
    updater = updater_for(settings, opted_in, uv_install(tmp_path))

    # Later than the alert was queued, so it is due.
    assert not await schedule.maybe_update(updater, datetime(2099, 1, 1, 4, 20, tzinfo=UTC))


async def test_an_alert_held_for_later_does_not_hold_the_update_up(
    tmp_path: Path, settings: Settings, opted_in: Repo
) -> None:
    """It waits in the database either way; a restart does not lose it."""
    await queue_an_alert(opted_in)
    updater = updater_for(settings, opted_in, uv_install(tmp_path))

    # Earlier than the alert's next attempt, as quiet hours or a retry delay would make it.
    assert await schedule.maybe_update(updater, AT_FOUR)
    await updater.settle()


async def test_not_without_something_to_restart_it(
    tmp_path: Path, settings: Settings, opted_in: Repo
) -> None:
    updater = updater_for(settings, opted_in, uv_install(tmp_path, supervisor=None))

    assert not await schedule.maybe_update(updater, AT_FOUR)


async def test_a_failed_automatic_update_waits_for_the_next_night(
    tmp_path: Path, settings: Settings, opted_in: Repo
) -> None:
    install = uv_install(tmp_path, tool=fake_uv(tmp_path, exit_code=1))
    updater = updater_for(settings, opted_in, install)
    await schedule.maybe_update(updater, AT_FOUR)
    await updater.settle()

    assert not await schedule.maybe_update(updater, AT_FOUR.replace(minute=40))


def zone_where_it_is_four_now() -> str:
    """A fixed-offset zone whose clock currently reads 04:xx."""
    offset = (QUIET - datetime.now(UTC).hour + 12) % 24 - 12
    # Etc/GMT names count the other way round: Etc/GMT-2 is two hours ahead of UTC.
    return "Etc/GMT" if offset == 0 else f"Etc/GMT{-offset:+d}"


async def test_a_copy_that_just_started_does_not_update_straight_away(
    tmp_path: Path, settings: Settings, opted_in: Repo
) -> None:
    """The Windows launcher reads an exit in the first seconds as a failed start."""
    await opted_in.settings.update(timezone=zone_where_it_is_four_now())
    stop = asyncio.Event()
    updater = updater_for(settings, opted_in, uv_install(tmp_path), stop)

    loop = asyncio.create_task(schedule.run_automatically(updater, stop))
    await asyncio.sleep(0.2)
    stop.set()
    await loop

    assert updater.phase is Phase.IDLE
