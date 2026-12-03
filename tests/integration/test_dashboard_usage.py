"""Usage statistics in the dashboard: pages and actions by route only, and the switch.

Moved out of test_usage_statistics.py, which covers the sending side without FastAPI.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from marktplaats_monitor.config import Settings
from marktplaats_monitor.db import Repo
from marktplaats_monitor.telemetry import recorder
from marktplaats_monitor.web.server import create_app
from tests.conftest import LOCAL_CLIENT


@pytest.fixture
def dashboard(tmp_path: Path, repo: Repo) -> Iterator[TestClient]:
    settings = Settings(_env_file=None, db_path=tmp_path / "app.db", web_enabled=True)  # type: ignore[call-arg]
    http = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200)))
    with TestClient(create_app(settings, repo, http=http), client=LOCAL_CLIENT) as client:
        recorder.activate()
        yield client


def test_pages_and_actions_are_recorded_by_route_only(dashboard: TestClient) -> None:
    dashboard.get("/searches", headers={"user-agent": "Mozilla/5.0 (iPhone) Mobile"})
    dashboard.post("/settings", data={"key": "theme", "value": "dark"})
    dashboard.get("/api/health")

    events = recorder.take_events()

    assert [(e.name, e.properties.get("page") or e.properties.get("feature")) for e in events] == [
        ("page_viewed", "/searches"),
        ("feature_used", "/settings"),
    ]
    assert events[0].properties["screen"] == "phone"


def test_outside_links_are_recorded_by_name(dashboard: TestClient) -> None:
    dashboard.post("/api/out", content="kofi:settings")
    dashboard.post("/api/out", content="https://evil.example:anything")

    events = recorder.take_events()

    assert [(e.name, e.properties) for e in events] == [
        ("link_opened", {"link": "kofi", "place": "settings"})
    ]


def test_the_settings_page_has_a_switch_that_saves(dashboard: TestClient, repo: Repo) -> None:
    page = dashboard.get("/settings").text
    assert 'data-setting="telemetry"' in page
    assert "telemetry.md" in page

    saved = dashboard.post("/settings", data={"key": "telemetry", "value": "0"})

    assert saved.json() == {"ok": True}
    assert not recorder.is_active()
    assert 'data-setting="telemetry" checked' not in dashboard.get("/settings").text


def test_deal_badges_can_be_switched_off_for_the_whole_dashboard(
    dashboard: TestClient, repo: Repo
) -> None:
    assert 'data-deal-badges="off"' not in dashboard.get("/settings").text

    saved = dashboard.post("/settings", data={"key": "deal_badges", "value": "0"})

    assert saved.json() == {"ok": True}
    page = dashboard.get("/settings").text
    assert 'data-deal-badges="off"' in page
    assert 'data-setting="deal_badges" checked' not in page


def test_settings_show_one_section_at_a_time_with_support_under_each(
    dashboard: TestClient,
) -> None:
    page = dashboard.get("/settings").text

    assert '<div class="settings" data-tabs>' in page
    assert 'href="#support"' not in page
    assert page.index('class="settings__support"') > page.index('id="about"')
