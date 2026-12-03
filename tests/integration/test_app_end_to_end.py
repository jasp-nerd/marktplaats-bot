"""The whole app, start to finish, without touching the network.

Uses the same offline mode that `MARKTPLAATS_MONITOR_FETCH_MODE=mock` gives you, with a
search answer recorded from the live site, so this is also a demonstration that the mode
works.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import socket
import time
from pathlib import Path

import httpx
import pytest
import structlog

from marktplaats_monitor.app import Application
from marktplaats_monitor.config import Settings
from marktplaats_monitor.db import Database, Repo, apply_pending
from marktplaats_monitor.engine.poller import Poller
from marktplaats_monitor.engine.update.detect import Install, InstallKind
from marktplaats_monitor.engine.update.releases import LATEST_KEY
from marktplaats_monitor.engine.update.runner import RESTART_EXIT_CODE
from marktplaats_monitor.marktplaats.urls import SearchSpec
from marktplaats_monitor.rules import SearchDraft

RECORDED = Path(__file__).parent.parent / "fixtures" / "marktplaats" / "search_nl_since.json"


def write_scenario(directory: Path) -> list[str]:
    """A search answer as Marktplaats gave it. Returns the listings' dedup keys."""
    directory.mkdir(parents=True, exist_ok=True)
    recorded = json.loads(RECORDED.read_text(encoding="utf-8"))
    (directory / "search.json").write_text(json.dumps(recorded), encoding="utf-8")
    return [f"nl:{row['itemId']}" for row in recorded["body"]["listings"]]


@pytest.fixture
def scenario(tmp_path: Path) -> list[str]:
    return write_scenario(tmp_path / "scenario")


@pytest.fixture
def offline_settings(tmp_path: Path, scenario: list[str]) -> Settings:
    del scenario
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        db_path=tmp_path / "app.db",
        fetch_mode="mock",
        mock_scenario_dir=tmp_path / "scenario",
        poll_default_interval_s=10,
        first_run_mode="newest",
        log_level="WARNING",
        # No dashboard here: these tests are about checking searches, and binding a real
        # port would make them fail whenever anything else is using it.
        web_enabled=False,
    )


async def add_search(settings: Settings, query: str = "fiets", **fields: object) -> int:
    async with Database(settings.db_path) as db:
        await apply_pending(db)
        return await Repo(db).searches.add(
            SearchDraft(
                name=query,
                source_url=f"https://www.marktplaats.nl/q/{query}/",
                spec=SearchSpec(query=query),
                interval_s=10,
                **fields,  # type: ignore[arg-type]
            )
        )


async def run_briefly(app: Application, seconds: float = 1.0) -> None:
    """Start the app, let it settle, then ask it to stop the way a signal would."""
    task = asyncio.create_task(app.run())
    await asyncio.sleep(seconds)
    app.request_stop()
    await asyncio.wait_for(task, timeout=5)


async def test_the_app_finds_listings_and_queues_one_as_a_test(
    offline_settings: Settings, scenario: list[str]
) -> None:
    search_id = await add_search(offline_settings)
    async with Database(offline_settings.db_path) as db:
        await Repo(db).destinations.add(
            kind="webhook", name="sink", config={"url": "https://example.invalid/hook"}
        )

    # Searches start within a few seconds of each other, so give it time for one check.
    await run_briefly(Application(offline_settings), seconds=4)

    async with Database(offline_settings.db_path) as db:
        repo = Repo(db)
        state = await repo.searches.state(search_id)
        assert state.last_success_at is not None
        assert await repo.listings.seen(search_id, scenario) == set(scenario)
        # first_run_mode="newest" announces exactly one listing, as a delivery test.
        assert await repo.outbox.depth() <= 1
        assert await repo.state.heartbeat_at() is not None


async def test_shutdown_is_prompt(offline_settings: Settings) -> None:
    """A slow shutdown means Docker kills the process mid-send instead of letting it finish."""
    await add_search(offline_settings)
    app = Application(offline_settings)
    task = asyncio.create_task(app.run())
    await asyncio.sleep(0.5)

    started = time.monotonic()
    app.request_stop()
    await asyncio.wait_for(task, timeout=5)
    elapsed = time.monotonic() - started

    assert elapsed < 2.0, f"took {elapsed:.1f}s to stop; sleeps must be interruptible"


async def test_a_search_added_while_running_is_picked_up(offline_settings: Settings) -> None:
    async with Database(offline_settings.db_path) as db:
        await apply_pending(db)
    app = Application(offline_settings)
    task = asyncio.create_task(app.run())
    await asyncio.sleep(0.3)

    search_id = await add_search(offline_settings, "later")
    app.searches_changed.set()
    await asyncio.sleep(4)
    app.request_stop()
    await asyncio.wait_for(task, timeout=5)

    async with Database(offline_settings.db_path) as db:
        state = await Repo(db).searches.state(search_id)
    assert state.last_check_at is not None, "a search added while running starts by itself"


async def test_a_search_that_crashes_does_not_stop_the_others(
    offline_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    await add_search(offline_settings, "crashy")
    real_check = Poller.check

    async def crash_one(self: Poller, searches: list, states: dict) -> object:  # type: ignore[type-arg]
        if searches[0].spec.query == "crashy":
            raise RuntimeError("boom")
        return await real_check(self, searches, states)

    monkeypatch.setattr(Poller, "check", crash_one)
    other = await add_search(offline_settings, "fiets")

    with structlog.testing.capture_logs() as events:
        await run_briefly(Application(offline_settings), seconds=4)

    assert any(e["event"] == "scheduler.crashed" for e in events)
    async with Database(offline_settings.db_path) as db:
        assert (await Repo(db).searches.state(other)).last_success_at is not None


# --- Updating from the dashboard -----------------------------------------------------------


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def fake_uv(tmp_path: Path) -> Install:
    """uv and the tool environment's Python, as stand-in scripts (see test_self_update)."""
    uv = tmp_path / "uv"
    uv.write_text("#!/usr/bin/env python3\nprint('Updated marktplaats-monitor')\n")
    python = tmp_path / "python"
    python.write_text("#!/usr/bin/env python3\nprint('99.0.0')\n")
    for script in (uv, python):
        script.chmod(0o755)
    return Install(
        kind=InstallKind.UV_TOOL,
        supervisor="systemd",
        tool=uv,
        python=python,
        tool_env={"UV_TOOL_DIR": str(tmp_path / "tools")},
    )


async def test_the_app_exits_with_the_restart_code_after_an_update(
    tmp_path: Path, repo: Repo
) -> None:
    """Button to exit code: what the installers' services see when an update is done."""
    await repo.state.set(LATEST_KEY, "99.0.0")
    await repo.settings.update(onboarded=True)
    port = free_port()
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        db_path=repo.db.path,  # the test's database, which already says a release is out
        fetch_mode="mock",
        mock_scenario_dir=tmp_path,
        web_port=port,
        log_level="WARNING",
    )
    app = Application(settings, install=fake_uv(tmp_path))
    running = asyncio.create_task(app.run())
    try:
        response: httpx.Response | None = None
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as http:
            # Until the dashboard is listening, for up to ten seconds.
            for _ in range(200):
                with contextlib.suppress(httpx.TransportError):
                    response = await http.post("/api/update")
                if response is not None:
                    break
                await asyncio.sleep(0.05)
        exit_code = await asyncio.wait_for(running, timeout=20)
    finally:
        running.cancel()

    assert response is not None
    assert (response.status_code, exit_code) == (202, RESTART_EXIT_CODE)
