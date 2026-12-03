from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from marktplaats_monitor import config
from marktplaats_monitor.config import Settings
from marktplaats_monitor.validation import MIN_INTERVAL_S


def test_defaults_are_conservative() -> None:
    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.poll_default_interval_s >= MIN_INTERVAL_S
    assert settings.first_run_mode == "silent", "a new search must not replay the catalog"
    assert settings.keep_raw_json is False, "storing seller payloads should be opt-in"
    assert settings.web_host == "127.0.0.1", "the web UI must not listen publicly by default"


def test_web_ui_starts_when_token_is_supplied() -> None:
    settings = Settings(_env_file=None, web_enabled=True, web_auth_token=SecretStr("s3cret"))  # type: ignore[call-arg]

    assert settings.web_enabled is True
    assert settings.web_auth_token is not None
    assert "s3cret" not in repr(settings), "secrets must not leak through repr"


def test_mock_mode_requires_a_scenario_directory() -> None:
    with pytest.raises(ValidationError, match="MOCK_SCENARIO_DIR"):
        Settings(_env_file=None, fetch_mode="mock")  # type: ignore[call-arg]


def test_poll_interval_below_floor_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, poll_default_interval_s=0)  # type: ignore[call-arg]


def test_unknown_keys_do_not_stop_the_app_starting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A leftover VINTED_SNIPER_ line or another program's PUID used to be fatal."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("PUID=1000\nVINTED_SNIPER_WEB_PORT=9000\n", encoding="utf-8")

    assert Settings().web_port == 8090


def test_unknown_keys_of_ours_are_named_for_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(
        "PUID=1000\n# MARKTPLAATS_MONITOR_OLD=1\nVINTED_SNIPER_WEB_PORT=9000\n"
        "MARKTPLAATS_MONITOR_WEB_PORT=8001\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("MARKTPLAATS_MONITOR_WEB_PROT", "8002")

    # Another program's keys in a shared .env are none of our business.
    assert Settings.unknown_keys() == ["MARKTPLAATS_MONITOR_WEB_PROT"]


def test_the_installers_own_variables_are_not_called_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """install.sh's MARKTPLAATS_MONITOR_AUTOSTART and friends warned at every start."""
    monkeypatch.chdir(tmp_path)
    for name in ("MARKTPLAATS_MONITOR_AUTOSTART", "MARKTPLAATS_MONITOR_NO_BROWSER"):
        monkeypatch.setenv(name, "1")

    assert Settings.unknown_keys() == []


def test_a_value_from_the_env_file_is_said_to_come_from_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("MARKTPLAATS_MONITOR_WEB_PORT=8001\n", encoding="utf-8")

    assert Settings().source("web_port") == "env file"


def test_an_existing_data_folder_keeps_being_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Upgrading must not strand someone's searches in a file the app stopped reading."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config, "in_container", lambda: False)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "app.db").write_bytes(b"")

    assert config.default_db_path() == config.LEGACY_DB_PATH


def test_a_fresh_install_uses_the_user_data_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config, "in_container", lambda: False)

    path = config.default_db_path()

    assert path.name == "app.db"
    assert path.parent.name == "marktplaats-monitor"


def test_a_container_keeps_the_relative_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config, "in_container", lambda: True)

    assert config.default_db_path() == config.LEGACY_DB_PATH


def test_the_time_zone_falls_back_to_tz(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TZ", "Europe/Paris")

    assert Settings(_env_file=None).timezone == "Europe/Paris"  # type: ignore[call-arg]


@pytest.mark.parametrize("value", [":/etc/localtime", "CET-1CEST,M3.5.0,M10.5.0/3", "Mars/Olympus"])
def test_a_time_zone_the_app_cannot_read_falls_back_with_a_warning(
    value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Systems set TZ in POSIX forms zoneinfo cannot read; that stopped the app starting."""
    monkeypatch.setattr(config, "system_timezone", lambda: "Europe/Amsterdam")
    monkeypatch.setenv("TZ", value)

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.timezone == "Europe/Amsterdam"
    assert "Europe/Amsterdam is used" in settings.warnings[0]


def test_a_bad_setting_is_explained_in_one_paragraph() -> None:
    with pytest.raises(ValidationError) as raised:
        Settings(_env_file=None, web_port="abc")  # type: ignore[call-arg,arg-type]

    assert config.explain(raised.value).startswith(
        "marktplaats-monitor can't start because of its settings. "
        "MARKTPLAATS_MONITOR_WEB_PORT is set to 'abc': "
    )


def test_a_value_from_the_environment_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MARKTPLAATS_MONITOR_WEB_PORT", "8123")

    assert Settings(_env_file=None).source("web_port") == "environment"  # type: ignore[call-arg]


def test_a_value_from_the_env_file_says_so(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("MARKTPLAATS_MONITOR_WEB_PORT=8123\n", encoding="utf-8")

    assert Settings(_env_file=env_file).source("web_port") == "env file"  # type: ignore[call-arg]


def test_an_unset_value_is_the_default() -> None:
    assert Settings(_env_file=None).source("web_port") == "default"  # type: ignore[call-arg]


def test_every_setting_says_what_it_does() -> None:
    """The dashboard's Advanced list shows these; a blank one would hide a setting's purpose."""
    assert [name for name, field in Settings.model_fields.items() if not field.description] == []
