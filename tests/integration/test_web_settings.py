"""Settings: preferences that save as they change, updates, the password and phone access,
signing in, and the language switch.

Two rules matter more than any screen: other devices are only let in while there is a
password, and the password only goes while they are not. The last tests run the real
server and move it between addresses.
"""

from __future__ import annotations

import asyncio
import socket
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from marktplaats_monitor import __version__, managed
from marktplaats_monitor.cli import admin
from marktplaats_monitor.config import Settings
from marktplaats_monitor.db import Database, Repo
from marktplaats_monitor.engine.update.detect import Install, InstallKind
from marktplaats_monitor.engine.update.releases import LATEST_KEY
from marktplaats_monitor.engine.update.runner import Updater
from marktplaats_monitor.i18n import t
from marktplaats_monitor.telemetry import recorder
from marktplaats_monitor.web import security
from marktplaats_monitor.web.server import SESSION_COOKIE, serve
from tests.integration.web_kit import BASE, text_of

PASSWORD = "plum-tree-42"
NEWER = "99.0.0"
JSON = {"Accept": "application/json"}


@pytest.fixture(autouse=True)
def home_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """This computer is on a home network, whatever network the test runs on."""
    monkeypatch.setattr("marktplaats_monitor.network.lan_addresses", lambda: ["192.168.1.20"])


def save(web: TestClient, **field: str) -> Any:
    """One autosaved field, as ui/forms.js posts it."""
    return web.post("/settings", data=field, headers=JSON)


def from_address(web: TestClient, address: str) -> TestClient:
    """Another device talking to the same running dashboard."""
    return TestClient(web.app, base_url=BASE, client=(address, 50000))


def set_password(web: TestClient, new: str, current: str | None = None) -> Any:
    data = {"new_password": new}
    if current is not None:
        data["current_password"] = current
    return web.post("/settings/password", data=data, headers=JSON)


def remove_password(web: TestClient, current: str) -> Any:
    return web.post("/settings/password/remove", data={"remove_password": current}, headers=JSON)


def phone(web: TestClient, allow: bool, **fields: str) -> Any:
    return web.post(
        "/settings/phone", data={"allow": "1" if allow else "0", **fields}, headers=JSON
    )


# --- Preferences that save as they change -------------------------------------------------


async def test_a_choice_saves_on_its_own(web: TestClient, repo: Repo) -> None:
    answer = save(web, theme="dark")

    assert (answer.json()["ok"], (await repo.settings.get()).theme) == (True, "dark")


async def test_a_switch_saves_as_on_and_off(web: TestClient, repo: Repo) -> None:
    save(web, deal_badges="off")

    assert (await repo.settings.get()).deal_badges is False
    assert 'name="deal_badges" checked' not in web.get("/settings").text


async def test_an_unknown_time_zone_is_refused_in_words(web: TestClient, repo: Repo) -> None:
    answer = save(web, timezone="Mars/Olympus")

    assert answer.json()["errors"] == {"timezone": t("web.settings.timezone_bad", "nl")}
    assert (await repo.settings.get()).timezone is None


async def test_the_browsers_time_zone_is_kept_when_none_was_set(
    make_web: Callable[..., TestClient], repo: Repo
) -> None:
    """UTC here stands for "the computer's zone couldn't be read": nobody set it."""
    web = make_web()
    context = web.app.state.ctx  # type: ignore[attr-defined]
    context.settings = Settings.model_construct(
        _fields_set={"db_path", "web_enabled"}, **context.settings.model_dump()
    )
    assert "data-guess-tz" in web.get("/settings").text

    web.post("/settings", json={"timezone_guess": "Europe/Brussels"}, headers=JSON)

    assert (await repo.settings.get()).timezone == "Europe/Brussels"


async def test_the_browsers_time_zone_never_replaces_a_chosen_one(
    web: TestClient, repo: Repo
) -> None:
    await repo.settings.update(timezone="Europe/Paris")

    web.post("/settings", json={"timezone_guess": "Europe/Brussels"}, headers=JSON)

    assert (await repo.settings.get()).timezone == "Europe/Paris"


async def test_a_health_check_address_gets_https_in_front(web: TestClient, repo: Repo) -> None:
    save(web, healthcheck_url="hc-ping.com/abc")

    assert (await repo.settings.get()).healthcheck_url == "https://hc-ping.com/abc"


def test_an_unknown_setting_is_refused(web: TestClient) -> None:
    assert save(web, colour="red").status_code == 400


def test_two_fields_in_one_post_are_refused(web: TestClient) -> None:
    assert save(web, theme="dark", language="en").status_code == 400


def test_the_request_budget_is_shown_but_not_changed_here(
    make_web: Callable[..., TestClient],
) -> None:
    web = make_web(max_requests_per_s=2.5)

    page = web.get("/settings").text
    answer = save(web, request_budget="9")

    assert "2.5" in text_of(page)
    assert "MARKTPLAATS_MONITOR_MAX_REQUESTS_PER_S" in page
    assert answer.status_code == 400


async def test_the_language_switch_saves_and_returns(web: TestClient, repo: Repo) -> None:
    answer = web.post(
        "/language", data={"language": "fr", "next": "/settings"}, follow_redirects=False
    )

    assert (answer.headers["location"], (await repo.settings.get()).language) == (
        "/settings",
        "fr",
    )


def test_the_language_switch_never_leaves_the_dashboard(web: TestClient) -> None:
    answer = web.post(
        "/language", data={"language": "en", "next": "//evil.example/"}, follow_redirects=False
    )

    assert answer.headers["location"] == "/"


async def test_a_blocked_seller_can_be_unblocked(web: TestClient, repo: Repo) -> None:
    await repo.sellers.block("be", 7, name="Piet")
    assert "Piet" in text_of(web.get("/settings").text)

    web.post("/sellers/be/7/unblock")

    assert await repo.sellers.blocked() == frozenset()


# --- Usage statistics ---------------------------------------------------------------------


@pytest.fixture
def recording(web: TestClient) -> Iterator[TestClient]:
    recorder.activate()
    yield web


def test_pages_and_actions_are_recorded_by_route_only(recording: TestClient) -> None:
    recording.get("/searches", headers={"user-agent": "Mozilla/5.0 (iPhone) Mobile"})
    save(recording, theme="dark")
    recording.get("/api/health")

    events = recorder.take_events()

    assert [(e.name, e.properties.get("page") or e.properties.get("feature")) for e in events] == [
        ("page_viewed", "/searches"),
        ("feature_used", "/settings"),
    ]
    assert events[0].properties["screen"] == "phone"


def test_a_vinted_link_name_is_not_recorded(recording: TestClient) -> None:
    recording.post("/api/out", content="vinted:feed")

    assert recorder.take_events() == []


def test_outside_links_are_recorded_by_name(recording: TestClient) -> None:
    recording.post("/api/out", content="kofi:settings")
    recording.post("/api/out", content="https://evil.example:anything")

    events = recorder.take_events()

    assert [(e.name, e.properties) for e in events] == [
        ("link_opened", {"link": "kofi", "place": "settings"})
    ]


def test_usage_statistics_can_be_switched_off(recording: TestClient) -> None:
    assert 'name="telemetry" checked' in recording.get("/settings").text

    saved = save(recording, telemetry="off")

    assert saved.json()["ok"] is True
    assert not recorder.is_active()
    assert 'name="telemetry" checked' not in recording.get("/settings").text


async def test_usage_statistics_set_in_the_environment_stay(
    make_web: Callable[..., TestClient],
) -> None:
    web = make_web(telemetry=True)

    answer = save(web, telemetry="off")

    assert answer.status_code == 400
    assert "MARKTPLAATS_MONITOR_TELEMETRY" in web.get("/settings").text


# --- Updates -------------------------------------------------------------------------------


@pytest.fixture
def with_install(
    make_web: Callable[..., TestClient], tmp_path: Path, repo: Repo
) -> Iterator[Callable[[Install], TestClient]]:
    updaters: list[tuple[TestClient, Updater]] = []

    def build(install: Install) -> TestClient:
        settings = Settings(_env_file=None, db_path=tmp_path / "app.db")  # type: ignore[call-arg]
        updater = Updater(settings, repo, asyncio.Event(), install, restart_grace_s=0)
        web = make_web(updater=updater)
        updaters.append((web, updater))
        return web

    yield build
    for web, updater in updaters:
        # An update started by a test runs on the client's own loop; let it finish there.
        web.portal.call(updater.settle)  # type: ignore[union-attr]


def uv_install(tmp_path: Path, **kwargs: Any) -> Install:
    """A uv tool install whose uv refuses to run, so nothing really upgrades."""
    uv = tmp_path / "uv"
    uv.write_text("#!/bin/sh\nexit 1\n")
    uv.chmod(0o755)
    return Install(kind=InstallKind.UV_TOOL, tool=uv, **({"supervisor": "launchd"} | kwargs))


@pytest.fixture
async def released(repo: Repo) -> Repo:
    await repo.settings.update(onboarded=True)
    await repo.state.set(LATEST_KEY, NEWER)
    return repo


@pytest.mark.usefixtures("released")
def test_the_banner_offers_the_button_where_it_can_update_itself(
    tmp_path: Path, with_install: Callable[[Install], TestClient]
) -> None:
    page = with_install(uv_install(tmp_path)).get("/").text

    assert "data-update-now" in page
    assert f"https://github.com/jasp-nerd/marktplaats-monitor/releases/tag/v{NEWER}" in page


@pytest.mark.usefixtures("released")
def test_docker_gets_the_command_instead_of_the_button(
    with_install: Callable[[Install], TestClient],
) -> None:
    page = with_install(Install(kind=InstallKind.DOCKER, supervisor=None)).get("/").text

    assert ("data-update-now" in page, "docker compose pull" in page) == (False, True)


async def test_no_banner_when_up_to_date(
    tmp_path: Path, with_install: Callable[[Install], TestClient], repo: Repo
) -> None:
    await repo.settings.update(onboarded=True)
    await repo.state.set(LATEST_KEY, __version__)

    assert "data-update=" not in with_install(uv_install(tmp_path)).get("/").text


@pytest.mark.usefixtures("released")
def test_the_button_is_refused_from_another_site(
    tmp_path: Path, with_install: Callable[[Install], TestClient]
) -> None:
    web = with_install(uv_install(tmp_path))

    assert web.post("/api/update", headers={"Origin": "https://evil.example"}).status_code == 403


@pytest.mark.usefixtures("released")
def test_the_button_starts_an_update(
    tmp_path: Path, with_install: Callable[[Install], TestClient]
) -> None:
    answer = with_install(uv_install(tmp_path)).post("/api/update", headers={"Origin": BASE})

    assert (answer.status_code, answer.json()["phase"]) == (202, "upgrading")


@pytest.mark.usefixtures("released")
async def test_the_status_reports_a_failed_upgrade(
    tmp_path: Path, with_install: Callable[[Install], TestClient]
) -> None:
    web = with_install(uv_install(tmp_path))
    web.post("/api/update", headers={"Origin": BASE})

    status = web.get("/api/update").json()
    for _ in range(100):
        if status["phase"] != "upgrading":
            break
        await asyncio.sleep(0.05)  # the update runs on the client's own loop and thread
        status = web.get("/api/update").json()

    assert (status["phase"], bool(status["message"])) == ("failed", True)


def test_nothing_newer_is_a_clear_refusal(
    tmp_path: Path, with_install: Callable[[Install], TestClient]
) -> None:
    answer = with_install(uv_install(tmp_path)).post("/api/update", headers={"Origin": BASE})

    assert (answer.status_code, answer.json()["ok"], bool(answer.json()["message"])) == (
        409,
        False,
        True,
    )


async def test_automatic_updates_can_be_switched_on_where_they_work(
    tmp_path: Path, with_install: Callable[[Install], TestClient], repo: Repo
) -> None:
    save(with_install(uv_install(tmp_path)), auto_update="on")

    assert (await repo.settings.get()).auto_update


async def test_automatic_updates_are_refused_without_a_supervisor(
    tmp_path: Path, with_install: Callable[[Install], TestClient], repo: Repo
) -> None:
    answer = save(with_install(uv_install(tmp_path, supervisor=None)), auto_update="on")

    assert (answer.status_code, (await repo.settings.get()).auto_update) == (400, False)


def test_the_settings_page_offers_automatic_updates_only_where_they_work(
    tmp_path: Path, with_install: Callable[[Install], TestClient]
) -> None:
    supervised = with_install(uv_install(tmp_path)).get("/settings").text
    docker = with_install(Install(kind=InstallKind.DOCKER, supervisor=None)).get("/settings").text

    assert ('name="auto_update"' in supervised, 'name="auto_update"' in docker) == (True, False)


async def test_installing_updates_by_itself_shows_the_new_version(
    web: TestClient, repo: Repo
) -> None:
    await repo.settings.update(update_check=False, auto_update=True)
    await repo.state.set(LATEST_KEY, NEWER)

    page = text_of(web.get("/settings").text)

    assert t("web.banner.update_title", "nl", version=NEWER) in page


# --- Docker ----------------------------------------------------------------------------------


def test_settings_in_docker_explain_the_port_instead_of_a_switch(
    make_web: Callable[..., TestClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(security, "in_container", lambda: True)
    monkeypatch.setattr("marktplaats_monitor.web.routes.settings_page.in_container", lambda: True)

    page = make_web(web_host="0.0.0.0").get("/settings").text

    assert (
        t("web.settings.phone_off", "nl") in text_of(page),
        'action="/settings/phone"' in page,
    ) == (
        False,
        False,
    )
    assert t("web.settings.phone_docker", "nl") in text_of(page)
    assert 'action="/settings/stop"' not in page


def test_stop_in_docker_says_how_instead(web: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("marktplaats_monitor.web.routes.settings_page.in_container", lambda: True)

    answer = web.post("/settings/stop", follow_redirects=False)

    assert (answer.status_code, answer.headers["location"]) == (303, "/settings#about")


# --- The password ---------------------------------------------------------------------------


def test_a_password_set_in_settings_locks_the_dashboard(web: TestClient) -> None:
    set_password(web, PASSWORD)

    answer = from_address(web, "127.0.0.1").get("/", follow_redirects=False)

    assert answer.headers["location"].startswith("/login")


def test_whoever_set_the_password_stays_signed_in(web: TestClient) -> None:
    set_password(web, PASSWORD)

    assert web.get("/settings", follow_redirects=False).status_code == 200


def test_the_new_password_signs_in(web: TestClient) -> None:
    set_password(web, PASSWORD)
    visitor = from_address(web, "127.0.0.1")

    visitor.post("/login", data={"password": PASSWORD})

    assert visitor.get("/settings", follow_redirects=False).status_code == 200


async def test_the_password_is_stored_only_as_a_fingerprint(web: TestClient, repo: Repo) -> None:
    set_password(web, PASSWORD)

    stored = await repo.state.get("web_password")

    assert stored is not None and PASSWORD not in stored


def test_a_short_password_is_refused_in_words(web: TestClient) -> None:
    answer = set_password(web, "plum-tree")

    assert (answer.status_code, answer.json()["errors"]) == (
        400,
        {"new_password": t("web.access.password_short", "nl", n=security.MIN_PASSWORD_LENGTH)},
    )


def test_changing_needs_the_current_password(web: TestClient) -> None:
    set_password(web, PASSWORD)

    assert set_password(web, "another-one-9", current="wrong-guess").status_code == 403


def test_changing_signs_every_other_browser_out(web: TestClient) -> None:
    set_password(web, PASSWORD)
    other = from_address(web, "127.0.0.1")
    other.post("/login", data={"password": PASSWORD})

    set_password(web, "another-one-9", current=PASSWORD)

    assert other.get("/settings", follow_redirects=False).status_code == 303


def test_after_a_change_only_the_new_password_works(web: TestClient) -> None:
    set_password(web, PASSWORD)
    set_password(web, "another-one-9", current=PASSWORD)

    answer = from_address(web, "127.0.0.1").post("/login", data={"password": PASSWORD})

    assert answer.status_code == 401


def test_removing_the_password_opens_the_dashboard_again(web: TestClient) -> None:
    set_password(web, PASSWORD)

    remove_password(web, PASSWORD)

    visitor = from_address(web, "127.0.0.1")
    assert visitor.get("/settings", follow_redirects=False).status_code == 200


def test_removing_needs_the_current_password(web: TestClient) -> None:
    set_password(web, PASSWORD)

    assert remove_password(web, "nope-nope").status_code == 403


async def test_the_password_stays_while_other_devices_can_connect(
    web: TestClient, repo: Repo
) -> None:
    phone(web, True, new_password=PASSWORD)

    answer = remove_password(web, PASSWORD)

    assert answer.status_code == 400
    assert await security.password_required(Settings(_env_file=None), repo)  # type: ignore[call-arg]


def test_wrong_current_passwords_count_towards_the_sign_in_limit(web: TestClient) -> None:
    set_password(web, PASSWORD)
    for _ in range(security.LOGIN_ATTEMPTS):
        set_password(web, "another-one-9", current="wrong-guess")

    # Even the right one waits now, like a sign-in would.
    assert set_password(web, "another-one-9", current=PASSWORD).status_code == 403


def test_wrong_passwords_when_removing_count_towards_the_sign_in_limit(web: TestClient) -> None:
    set_password(web, PASSWORD)
    for _ in range(security.LOGIN_ATTEMPTS):
        remove_password(web, "wrong-guess")

    answer = web.post("/login", data={"password": PASSWORD}, follow_redirects=False)

    assert answer.status_code == 429


def test_five_wrong_passwords_make_sign_in_wait(web: TestClient) -> None:
    set_password(web, PASSWORD)
    visitor = from_address(web, "127.0.0.1")
    for _ in range(security.LOGIN_ATTEMPTS):
        visitor.post("/login", data={"password": "wrong-guess"})

    # Even the right one waits now, for the rest of the quarter hour.
    answer = visitor.post("/login", data={"password": PASSWORD}, follow_redirects=False)

    assert (answer.status_code, int(answer.headers["retry-after"]) > 14 * 60) == (429, True)


def test_a_wrong_password_is_said_in_words(web: TestClient) -> None:
    set_password(web, PASSWORD)

    answer = from_address(web, "127.0.0.1").post("/login", data={"password": "wrong-guess"})

    assert t("web.login.wrong", "nl") in text_of(answer.text)


def test_the_sign_in_limit_is_per_address(make_web: Callable[..., TestClient]) -> None:
    web = make_web(web_host="0.0.0.0")
    set_password(web, PASSWORD)
    guesser = from_address(web, "192.168.1.66")
    for _ in range(security.LOGIN_ATTEMPTS):
        guesser.post("/login", data={"password": "wrong-guess"})

    answer = from_address(web, "192.168.1.67").post(
        "/login", data={"password": PASSWORD}, follow_redirects=False
    )

    assert answer.status_code == 303


def test_signing_in_never_redirects_to_another_site(web: TestClient) -> None:
    set_password(web, PASSWORD)

    answer = from_address(web, "127.0.0.1").post(
        "/login", data={"password": PASSWORD, "next": "//evil.example/"}, follow_redirects=False
    )

    assert answer.headers["location"] == "/"


def test_signing_out_revokes_the_session_on_the_server(web: TestClient) -> None:
    set_password(web, PASSWORD)
    token = web.cookies.get(SESSION_COOKIE)

    web.post("/logout")

    replay = from_address(web, "127.0.0.1")
    replay.cookies.set(SESSION_COOKIE, token or "")
    assert replay.get("/settings", follow_redirects=False).status_code == 303


def test_a_suggested_password_is_offered(web: TestClient) -> None:
    assert t("web.settings.password_suggested", "nl") in text_of(web.get("/settings").text)


# --- A password from the environment --------------------------------------------------------


@pytest.fixture
def pinned(make_web: Callable[..., TestClient]) -> TestClient:
    return make_web(web_auth_token=SecretStr("from-the-env-1"))


def test_a_password_from_the_environment_cannot_be_changed_here(pinned: TestClient) -> None:
    answer = set_password(pinned, PASSWORD, current="from-the-env-1")

    assert answer.json()["message"] == t("web.access.from_env", "nl")


def test_settings_say_the_password_comes_from_the_environment(pinned: TestClient) -> None:
    page = text_of(pinned.get("/settings").text)

    assert t("web.settings.locked", "nl", var="MARKTPLAATS_MONITOR_WEB_AUTH_TOKEN") in page


def test_the_sign_in_page_says_where_a_forgotten_password_is(web: TestClient) -> None:
    set_password(web, PASSWORD)

    page = from_address(web, "127.0.0.1").get("/login").text

    assert "marktplaats-monitor reset-password" in page


def test_in_docker_the_sign_in_page_gives_the_docker_command(
    web: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("marktplaats_monitor.web.routes.auth.in_container", lambda: True)
    set_password(web, PASSWORD)

    page = from_address(web, "127.0.0.1").get("/login").text

    assert "docker compose exec marktplaats-monitor marktplaats-monitor reset-password" in page


# --- Phone access ---------------------------------------------------------------------------


async def test_phone_access_without_a_password_needs_one(web: TestClient, repo: Repo) -> None:
    answer = phone(web, True)

    assert (answer.status_code, await managed.phone_access(repo)) == (400, False)


async def test_phone_access_sets_the_password_given_with_it(web: TestClient, repo: Repo) -> None:
    phone(web, True, new_password=PASSWORD)

    assert await security.password_matches(Settings(_env_file=None), repo, PASSWORD)  # type: ignore[call-arg]


async def test_phone_access_moves_the_server_to_every_interface(
    web: TestClient, repo: Repo
) -> None:
    phone(web, True, new_password=PASSWORD)

    assert await managed.web_host(Settings(_env_file=None), repo) == "0.0.0.0"  # type: ignore[call-arg]
    assert web.app.state.ctx.rebind.is_set()  # type: ignore[attr-defined]


async def test_turning_phone_access_off_returns_to_this_computer(
    web: TestClient, repo: Repo
) -> None:
    phone(web, True, new_password=PASSWORD)

    phone(web, False)

    assert await managed.web_host(Settings(_env_file=None), repo) == "127.0.0.1"  # type: ignore[call-arg]


async def test_with_a_password_already_set_none_is_asked_for(web: TestClient, repo: Repo) -> None:
    set_password(web, PASSWORD)

    phone(web, True)

    assert await managed.phone_access(repo)


async def test_a_host_from_the_environment_wins(
    make_web: Callable[..., TestClient], repo: Repo
) -> None:
    pinned = make_web(web_host="192.168.1.20")

    answer = phone(pinned, True, new_password=PASSWORD)

    assert (answer.status_code, await managed.phone_access(repo)) == (400, False)


def test_in_docker_the_switch_explains_the_port_mapping(
    web: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(security, "in_container", lambda: True)

    answer = phone(web, True, new_password=PASSWORD)

    assert answer.json()["message"] == t("web.settings.phone_docker", "nl")


def test_settings_show_where_the_phone_can_open_it(web: TestClient) -> None:
    phone(web, True, new_password=PASSWORD)

    assert "http://192.168.1.20:8090" in web.get("/settings").text


def test_phone_access_is_refused_on_a_network_with_only_a_public_address(
    web: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A university network gave a tester's laptop 130.37.84.245, and the switch offered it."""
    monkeypatch.setattr("marktplaats_monitor.network.lan_addresses", lambda: [])

    answer = phone(web, True, new_password=PASSWORD)

    assert (answer.status_code, "Tailscale" in answer.json()["message"]) == (400, True)


async def test_a_refused_switch_stays_off(
    web: TestClient, repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("marktplaats_monitor.network.lan_addresses", lambda: [])

    phone(web, True, new_password=PASSWORD)

    assert not await managed.phone_access(repo)


def test_turning_phone_access_off_works_without_a_private_address(
    web: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    phone(web, True, new_password=PASSWORD)
    monkeypatch.setattr("marktplaats_monitor.network.lan_addresses", lambda: [])

    assert phone(web, False).status_code == 200


# --- Who can connect ------------------------------------------------------------------------


def test_with_phone_access_on_a_visitor_from_the_internet_is_refused(web: TestClient) -> None:
    phone(web, True, new_password=PASSWORD)

    assert from_address(web, "130.37.84.245").get("/login").status_code == 403


def test_with_phone_access_on_a_phone_on_the_wifi_gets_the_sign_in_page(web: TestClient) -> None:
    phone(web, True, new_password=PASSWORD)

    assert from_address(web, "192.168.1.30").get("/login").status_code == 200


def test_with_phone_access_on_the_internet_cannot_guess_passwords(web: TestClient) -> None:
    phone(web, True, new_password=PASSWORD)

    answer = from_address(web, "130.37.84.245").post("/login", data={"password": PASSWORD})

    assert answer.status_code == 403


def test_with_phone_access_on_the_internet_does_not_even_get_the_styles(web: TestClient) -> None:
    phone(web, True, new_password=PASSWORD)

    assert from_address(web, "130.37.84.245").get("/static/css/app.css").status_code == 403


def test_a_host_from_the_environment_refuses_the_internet_too(
    make_web: Callable[..., TestClient],
) -> None:
    web = make_web(web_host="0.0.0.0")

    assert from_address(web, "130.37.84.245").get("/healthz").status_code == 403


def test_in_docker_requests_from_the_bridge_are_served(make_web: Callable[..., TestClient]) -> None:
    """Port-mapped requests reach the container from Docker's bridge gateway."""
    web = make_web(web_host="0.0.0.0")

    assert from_address(web, "172.17.0.1").get("/manifest.webmanifest").status_code == 200


def test_tailscale_devices_are_served(make_web: Callable[..., TestClient]) -> None:
    web = make_web(web_host="0.0.0.0")

    assert from_address(web, "100.101.102.103").get("/manifest.webmanifest").status_code == 200


def test_a_public_proxy_address_lets_the_internet_in(make_web: Callable[..., TestClient]) -> None:
    web = make_web(web_host="0.0.0.0", web_public_url="https://finds.example.org")

    answer = from_address(web, "130.37.84.245").get(
        "/manifest.webmanifest", headers={"host": "finds.example.org"}
    )

    assert answer.status_code == 200


def test_allowing_the_internet_lets_it_in(make_web: Callable[..., TestClient]) -> None:
    web = make_web(web_host="0.0.0.0", web_allow_public=True)

    assert from_address(web, "130.37.84.245").get("/manifest.webmanifest").status_code == 200


def test_on_loopback_the_client_address_is_not_judged(web: TestClient) -> None:
    """Only this computer can connect then; a local proxy may still name the visitor."""
    assert from_address(web, "130.37.84.245").get("/manifest.webmanifest").status_code == 200


def test_the_moment_before_the_server_moves_back_is_guarded(web: TestClient) -> None:
    """Phone access off, but the server still listens everywhere until it has moved."""
    web.app.state.ctx.listening_on = "0.0.0.0"  # type: ignore[attr-defined]

    assert from_address(web, "130.37.84.245").get("/healthz").status_code == 403


# --- Forgotten passwords ----------------------------------------------------------------------


async def test_reset_password_prints_a_new_one_that_works(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The handler, not cli.main: main configures logging for the whole test process.
    settings = Settings(_env_file=None, db_path=tmp_path / "reset.db")  # type: ignore[call-arg]

    assert await admin._cmd_reset_password(settings) == 0
    printed = capsys.readouterr().out.split("is:\n\n  ", 1)[1].split("\n", 1)[0]

    async with Database(tmp_path / "reset.db") as db:
        assert await security.password_matches(settings, Repo(db), printed)


async def test_reset_password_leaves_an_environment_password_alone(tmp_path: Path) -> None:
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None, db_path=tmp_path / "reset.db", web_auth_token=SecretStr("from-env-1")
    )

    assert await admin._cmd_reset_password(settings) == 2


# --- The real server, moving --------------------------------------------------------------


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


async def _wait_for(
    http: httpx.AsyncClient, port: int, host: str, *, error: bool = False
) -> dict[str, Any]:
    """The access status once the server listens on `host` (and reports an error)."""
    async with asyncio.timeout(10):
        while True:
            try:
                answer = await http.get(f"http://127.0.0.1:{port}/api/access")
                status = dict(answer.json()) if answer.status_code == 200 else {}
                if status.get("listening_on") == host and bool(status.get("error")) == error:
                    return status
            except httpx.TransportError:
                pass  # between the old address and the new one
            await asyncio.sleep(0.05)


async def test_the_server_moves_to_every_interface_and_back_without_stopping(
    tmp_path: Path, repo: Repo
) -> None:
    port = _free_port()
    settings = Settings(_env_file=None, db_path=tmp_path / "app.db", web_port=port)  # type: ignore[call-arg]
    stop = asyncio.Event()
    running = asyncio.create_task(serve(settings, repo, stop))
    origin = {"origin": f"http://127.0.0.1:{port}"}
    try:
        async with httpx.AsyncClient(timeout=5) as http:
            await _wait_for(http, port, "127.0.0.1")
            moved = await http.post(
                f"http://127.0.0.1:{port}/settings/phone",
                data={"allow": "1", "new_password": PASSWORD},
                headers=origin,
            )
            http.cookies.set(SESSION_COOKIE, moved.cookies[SESSION_COOKIE])
            await _wait_for(http, port, "0.0.0.0")
            await http.post(
                f"http://127.0.0.1:{port}/settings/phone", data={"allow": "0"}, headers=origin
            )
            back = await _wait_for(http, port, "127.0.0.1")
    finally:
        stop.set()
        await asyncio.wait_for(running, 10)

    assert back["error"] is None


async def test_an_address_that_cannot_be_taken_keeps_the_old_one_and_says_why(
    tmp_path: Path, repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An address from the documentation range: no machine has it, so it cannot be bound.
    monkeypatch.setattr(managed, "EVERY_INTERFACE", "203.0.113.7")
    port = _free_port()
    settings = Settings(_env_file=None, db_path=tmp_path / "app.db", web_port=port)  # type: ignore[call-arg]
    stop = asyncio.Event()
    running = asyncio.create_task(serve(settings, repo, stop))
    try:
        async with httpx.AsyncClient(timeout=5) as http:
            await _wait_for(http, port, "127.0.0.1")
            await http.post(
                f"http://127.0.0.1:{port}/settings/phone",
                data={"allow": "1", "new_password": PASSWORD},
                headers={"origin": f"http://127.0.0.1:{port}"},
            )
            status = await _wait_for(http, port, "127.0.0.1", error=True)
    finally:
        stop.set()
        await asyncio.wait_for(running, 10)

    assert "203.0.113.7" in status["error"]


async def test_a_port_already_in_use_stops_the_app_at_start(tmp_path: Path, repo: Repo) -> None:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = int(taken.getsockname()[1])
        settings = Settings(_env_file=None, db_path=tmp_path / "app.db", web_port=port)  # type: ignore[call-arg]

        with pytest.raises(SystemExit):
            await serve(settings, repo, asyncio.Event())
