"""Process settings, read once from the environment at startup.

Everything a *user* owns — searches, destinations, routing, per-search filters — lives in
SQLite instead, managed through the CLI or web UI. Keeping those two apart means there is
never a question of which copy of a setting wins.
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path
from typing import Literal

import platformdirs
from pydantic import AliasChoices, Field, PrivateAttr, SecretStr, ValidationError, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from marktplaats_monitor.engine.validation import (
    MIN_INTERVAL_S,
    RECOMMENDED_INTERVAL_S,
    InvalidInputError,
    parse_timezone,
)

# Ceiling for the 403 backoff ladder.
MAX_BACKOFF_S = 900


def in_container() -> bool:
    """Whether we are inside Docker or Podman.

    There, 0.0.0.0 is the only bind that works with published ports, and how far the
    dashboard is exposed is decided by the port mapping, which the app cannot see. The
    shipped docker-compose.yml publishes to the host's loopback only.
    """
    return Path("/.dockerenv").exists() or Path("/run/.containerenv").exists()


# Settings the dashboard has its own controls for. Unset, the dashboard decides; set, the
# environment wins and the dashboard says so (see managed.py).
DASHBOARD_MANAGED = frozenset({"telegram_bot_token", "web_auth_token", "web_host", "telemetry"})

# Where 1.x kept the database, relative to wherever the app was started.
LEGACY_DB_PATH = Path("./data/app.db")


def system_timezone() -> str:
    """The computer's own time zone, or UTC when it can't be told.

    Without this the default was UTC, and on a computer in Amsterdam every time on the
    dashboard and every quiet hour was an hour off. Read the way tzlocal does it, without
    the dependency: the /etc/localtime link (Linux and macOS) points into the zoneinfo
    folder, and Debian also writes the name to /etc/timezone. TZ itself is read by the
    field below. Windows has neither; the dashboard asks the browser there instead.
    """
    candidates: list[str] = []
    with contextlib.suppress(OSError):
        target = str(Path("/etc/localtime").resolve())
        if "zoneinfo/" in target:
            candidates.append(target.split("zoneinfo/", 1)[1])
    with contextlib.suppress(OSError):
        candidates.append(Path("/etc/timezone").read_text(encoding="utf-8").strip())
    for name in candidates:
        with contextlib.suppress(InvalidInputError):
            return parse_timezone(name)
    return "UTC"


def default_db_path() -> Path:
    """Where the database lives when MARKTPLAATS_MONITOR_DB_PATH does not say.

    In a container: ./data/app.db (the image sets the variable to /data/app.db anyway).
    Outside one, if ./data/app.db already exists it is kept, so an upgrade never strands
    someone's searches in a file the app has stopped reading. Otherwise the platform's
    per-user data folder (~/.local/share/marktplaats-monitor on Linux, ~/Library/Application
    Support/marktplaats-monitor on macOS, %LOCALAPPDATA%\\marktplaats-monitor on Windows), so the
    data does not depend on which directory the app happened to be started from.
    """
    if in_container() or LEGACY_DB_PATH.exists():
        return LEGACY_DB_PATH
    return platformdirs.user_data_path("marktplaats-monitor", appauthor=False) / "app.db"


ENV_FILE = ".env"

# Read by install.sh and install.ps1 (and the launchers they write), never by the app: not
# a typo or a key from an older version, so not worth a warning at every start.
INSTALLER_KEYS = frozenset(
    {
        "MARKTPLAATS_MONITOR_ALLOW_ROOT",
        "MARKTPLAATS_MONITOR_AUTOSTART",
        "MARKTPLAATS_MONITOR_NO_BROWSER",
        "MARKTPLAATS_MONITOR_PACKAGE",
        "MARKTPLAATS_MONITOR_DATA_DIR",
        "MARKTPLAATS_MONITOR_UNINSTALL",
    }
)


class Settings(BaseSettings):
    """Static configuration. Every field is documented in docs/configuration.md."""

    model_config = SettingsConfigDict(
        env_prefix="MARKTPLAATS_MONITOR_",
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        # Ignored rather than refused: a leftover VINTED_SNIPER_ line, PUID, or another
        # program's keys in a shared .env used to stop the app starting at all. The ones
        # that look meant for us are named in a warning instead; see `unknown_keys`.
        extra="ignore",
        # The timezone field also answers to TZ, which containers and systemd already set.
        populate_by_name=True,
    )

    # --- Storage -------------------------------------------------------------------
    db_path: Path = Field(
        default_factory=default_db_path,
        description="Path to the SQLite database file. Its parent directory is created on "
        "start. Defaults to ./data/app.db if that exists, else the per-user data folder.",
    )
    item_retention_days: int = Field(
        default=30,
        ge=1,
        description="Delete stored items older than this. Does not cause re-notification: "
        "what each search and seller watch has already seen is kept apart from the items.",
    )
    keep_raw_json: bool = Field(
        default=False,
        description="Store each item's raw API payload. Useful for debugging schema drift, "
        "but it keeps more seller data on disk than notifications need.",
    )

    # --- Time ----------------------------------------------------------------------
    timezone: str = Field(
        default_factory=system_timezone,
        validation_alias=AliasChoices("MARKTPLAATS_MONITOR_TIMEZONE", "TZ"),
        description="IANA time zone for quiet hours and the stats page, such as "
        "Europe/Paris. Falls back to TZ, then to the computer's own time zone. The "
        "dashboard's settings page overrides it.",
    )

    # --- Logging -------------------------------------------------------------------
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = Field(
        default="INFO", description="How much the app writes to its log."
    )
    log_format: Literal["console", "json"] = Field(
        default="console",
        description="'json' when something else collects the logs, 'console' for people.",
    )

    # --- Vinted transport ----------------------------------------------------------
    http_impersonate: bool = Field(
        default=False,
        description="Route Vinted requests through curl_cffi with a browser TLS fingerprint. "
        "Requires the 'impersonate' extra. Only needed if plain requests start getting 403s.",
    )
    proxy_file: Path | None = Field(
        default=None,
        description="Optional text file of proxy URLs, one per line. Off by default.",
    )
    session_rotate_minutes: int = Field(
        default=60,
        ge=1,
        description="Discard and re-bootstrap a site session once it reaches this age. "
        "Blocks correlate with session age more than with request rate.",
    )
    max_searches_per_s: float = Field(
        default=8.0,
        gt=0,
        description="At most this many searches leave this computer per second, all searches "
        "together; any more wait their turn. Vinted answered 12 a second from one address "
        "without complaint and started refusing at 20.",
    )
    request_timeout_s: float = Field(
        default=15.0, gt=0, description="Seconds to wait for Vinted before giving up on a request."
    )

    # --- Polling -------------------------------------------------------------------
    poll_default_interval_s: int = Field(
        default=RECOMMENDED_INTERVAL_S,
        ge=MIN_INTERVAL_S,
        description="Default seconds between checks for a new search. Per-search overrides "
        "live in the database.",
    )
    freshness_window_min: int = Field(
        default=20,
        ge=1,
        description="Skip listings the app can tell were already on Vinted this many minutes "
        "ago (it saw a newer listing by then). And after a gap longer than this, such as "
        "the app being off, the first check records what it missed without announcing it, "
        "so a restart never replays yesterday's catalog. A search's own 'ignore listings "
        "older than' overrides it.",
    )
    first_run_mode: Literal["silent", "newest"] = Field(
        default="silent",
        description="What a brand-new search does on its first check: 'silent' notifies "
        "nothing, 'newest' sends exactly one item so you can confirm delivery works.",
    )

    # --- Watchdog ------------------------------------------------------------------
    watchdog_stale_cycles: int = Field(
        default=10,
        ge=2,
        description="Consecutive checks with no newer listing before a search is called stale.",
    )
    watchdog_action: Literal["warn", "rotate"] = Field(
        default="warn",
        description="What to do about a stale search: log a warning, or also force a new session.",
    )

    # --- Delivery ------------------------------------------------------------------
    outbox_expiry_minutes: int = Field(
        default=60,
        ge=1,
        description="Give up on an undelivered notification after this long. A two-hour-old "
        "listing alert is not worth sending.",
    )
    telegram_bot_token: SecretStr | None = Field(
        default=None,
        description="A Telegram bot token fixed by the environment. Unset, the token pasted "
        "on the dashboard's Alerts page is used; set, it wins over that one.",
    )

    # --- Updating ------------------------------------------------------------------
    supervised: Literal["launchd", "systemd", "windows-launcher"] | None = Field(
        default=None,
        description="Set by the installers' start-at-login entries (the LaunchAgent, the "
        "systemd unit and the Windows launcher) to say that something starts the app again "
        "when it exits. With it, an update from the dashboard restarts the app into the new "
        "version by itself; without it, the dashboard says how to restart.",
    )

    # --- Usage statistics ----------------------------------------------------------
    telemetry: bool = Field(
        default=True,
        description="Send usage statistics and error reports (docs/telemetry.md). Unset, "
        "the switch in the dashboard's settings decides; set, it wins over the switch.",
    )

    # --- Development ---------------------------------------------------------------
    fetch_mode: Literal["live", "mock"] = Field(
        default="live",
        description="'mock' replays recorded responses from disk instead of calling Vinted.",
    )
    mock_scenario_dir: Path | None = Field(
        default=None, description="Where the recorded responses are, for fetch_mode 'mock'."
    )

    # --- Web UI --------------------------------------------------------------------
    web_enabled: bool = Field(
        default=True, description="The dashboard. Turn it off to use the command line only."
    )
    web_host: str = Field(
        default="127.0.0.1",
        description="Where the dashboard listens. Unset, the dashboard's phone access switch "
        "decides (loopback, or every interface); set, it wins over the switch.",
    )
    web_port: int = Field(default=8090, ge=1, le=65535, description="The dashboard's port.")
    web_auth_token: SecretStr | None = Field(
        default=None,
        description="A dashboard password fixed by the environment. Unset, the password is "
        "the one set in the dashboard's Settings, if any; set, it wins over that one.",
    )
    web_public_url: str | None = Field(
        default=None,
        description="The address the dashboard is reachable at from wherever you read your "
        "alerts — set it when the dashboard sits behind a reverse proxy or a tunnel. It "
        "becomes the Dashboard link in Discord messages. Unset, that link points at "
        "http://<web_host>:<web_port>.",
    )
    web_allowed_hosts: str | None = Field(
        default=None,
        description="Extra host names the dashboard answers to, comma-separated, such as "
        "'finds.example.org'. Always allowed without it: loopback, any IP address, the host "
        "of web_public_url, single-word names such as 'nas', and the names routers and VPNs "
        "hand out (.local, .lan, .home, .home.arpa, .internal, .fritz.box, .ts.net). Any "
        "other name is refused, which is what stops a DNS-rebinding web page from reading "
        "or changing the dashboard. Naming a public host here also lets visitors from the "
        "internet in, as web_allow_public does.",
    )
    web_allow_public: bool = Field(
        default=False,
        description="Let devices on the internet open the dashboard when it listens beyond "
        "this computer. Off, only this computer and private networks (home and office "
        "ranges, Tailscale) are served, whatever web_host says. Not needed behind a reverse "
        "proxy that only serves your network, or when web_public_url or web_allowed_hosts "
        "already name a public host.",
    )

    def source(self, name: str) -> Literal["environment", "TZ", "env file", "system", "default"]:
        """Where a setting's value came from, for the dashboard's Advanced list.

        Set values come from the environment or from the .env file; the environment wins
        when both say, so a name in os.environ is enough to tell them apart. The time
        zone may also come from TZ, or, unset, from the computer itself.
        """
        if name not in self.model_fields_set:
            return "system" if name == "timezone" else "default"
        # Names are matched without regard to case, as pydantic-settings reads them.
        environment = {variable.upper() for variable in os.environ}
        if f"MARKTPLAATS_MONITOR_{name.upper()}" in environment:
            return "environment"
        if name == "timezone" and "TZ" in environment:
            return "TZ"
        return "env file"

    @property
    def dashboard_url(self) -> str | None:
        """Where a notification may link the dashboard, or None while the web UI is off."""
        if not self.web_enabled:
            return None
        if self.web_public_url:
            return self.web_public_url.rstrip("/")
        # A wildcard bind is an instruction to the server, not an address a reader's
        # browser can open; loopback is the only honest guess left.
        host = "127.0.0.1" if self.web_host in {"0.0.0.0", "::"} else self.web_host
        return f"http://{host}:{self.web_port}"

    @property
    def allowed_host_names(self) -> list[str]:
        """`web_allowed_hosts` as a list of lower-case names, ports dropped."""
        names = []
        for raw in (self.web_allowed_hosts or "").split(","):
            name = raw.strip().lower()
            if "://" in name:
                name = name.split("://", 1)[1]
            name = name.split("/", 1)[0]
            if name.count(":") == 1:
                name = name.split(":", 1)[0]
            if name:
                names.append(name)
        return names

    # Settings that were set but could not be used, worded for the startup log.
    _warnings: list[str] = PrivateAttr(default_factory=list)

    @property
    def warnings(self) -> list[str]:
        return list(self._warnings)

    @model_validator(mode="after")
    def _check_coherent(self) -> Settings:
        given = "timezone" in self.model_fields_set
        try:
            self.timezone = parse_timezone(self.timezone)
        except InvalidInputError:
            # TZ is often set by the system in a form zoneinfo cannot read (":/etc/localtime",
            # "CET-1CEST,M3.5.0,M10.5.0/3"). Refusing to start over it helps nobody.
            fallback = system_timezone()
            self._warnings.append(
                f"The time zone {self.timezone!r} is not one this app can read (it wants a "
                f"name like Europe/Paris), so {fallback} is used. Set MARKTPLAATS_MONITOR_TIMEZONE "
                "to choose another."
            )
            self.timezone = fallback
        if not given:
            # Assigning above counts as setting it; the computer's own zone was not set by
            # anyone, and the Advanced list said "From the .env file" for it.
            self.model_fields_set.discard("timezone")
        if self.fetch_mode == "mock" and self.mock_scenario_dir is None:
            raise ValueError(
                "MARKTPLAATS_MONITOR_FETCH_MODE is 'mock' but MARKTPLAATS_MONITOR_MOCK_SCENARIO_DIR is not set."
            )
        return self

    @classmethod
    def unknown_keys(cls) -> list[str]:
        """VINTED_* names in the environment or the .env file that no setting reads.

        Usually a typo or a key from an older version, and silently ignoring it would leave
        someone wondering why their change did nothing.
        """
        known = {f"MARKTPLAATS_MONITOR_{name.upper()}" for name in cls.model_fields} | INSTALLER_KEYS
        names = set(os.environ) | _env_file_keys()
        return sorted(
            n for n in names if n.upper().startswith("VINTED_") and n.upper() not in known
        )


def _env_file_keys() -> set[str]:
    """The names the .env file sets, or none when there is no such file (the usual case)."""
    names = set()
    with contextlib.suppress(OSError):
        for line in Path(ENV_FILE).read_text(encoding="utf-8").splitlines():
            key = line.strip().removeprefix("export ").split("=", 1)[0].strip()
            if "=" in line and not key.startswith("#"):
                names.add(key)
    return names


def explain(error: ValidationError) -> str:
    """A settings error as one paragraph naming the variable, instead of a traceback."""
    problems = []
    for entry in error.errors():
        field = ".".join(str(part) for part in entry["loc"])
        message = entry["msg"].removeprefix("Value error, ")
        if field:
            problems.append(
                f"MARKTPLAATS_MONITOR_{field.upper()} is set to {entry.get('input')!r}: {message}."
            )
        else:
            problems.append(message.rstrip(".") + ".")
    return (
        "marktplaats-monitor can't start because of its settings. "
        + " ".join(problems)
        + " Fix or remove that line in your .env file, or in the environment: section of "
        "docker-compose.yml (then run docker compose up -d), and start it again."
    )
