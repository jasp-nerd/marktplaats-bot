"""How this copy was installed, and so whether and how it can update itself.

A copy installed with `uv tool` or pipx can be upgraded in place by one fixed command; a
Docker container is replaced, never patched, and a source checkout belongs to whoever
checked it out, so those only get told the command to run (update/runner.py).
"""

from __future__ import annotations

import os
import shutil
import sys
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from marktplaats_monitor.config import Settings, in_container

PACKAGE = "marktplaats-monitor"


class InstallKind(StrEnum):
    UV_TOOL = "uv-tool"
    PIPX = "pipx"
    DOCKER = "docker"
    SOURCE = "source"
    UVX = "uvx"
    OTHER = "other"


# What to type to update each kind by hand.
_MANUAL = {
    InstallKind.UV_TOOL: f"uv tool upgrade {PACKAGE}",
    InstallKind.PIPX: f"pipx upgrade {PACKAGE}",
    InstallKind.DOCKER: "docker compose pull && docker compose up -d",
    InstallKind.SOURCE: "git pull && uv sync",
    InstallKind.UVX: f"uvx {PACKAGE}@latest run",
    InstallKind.OTHER: f"pip install --upgrade {PACKAGE}",
}


# What to do around that command.
_MANUAL_HINT = {
    InstallKind.UV_TOOL: "Close marktplaats-monitor, run this, then start it again:",
    InstallKind.PIPX: "Run this, then restart marktplaats-monitor:",
    InstallKind.DOCKER: "In the folder with your docker-compose.yml, run:",
    InstallKind.SOURCE: "In your copy of the code, run this, then restart marktplaats-monitor:",
    InstallKind.UVX: "Stop marktplaats-monitor and start it again with:",
    InstallKind.OTHER: "Run this, then restart marktplaats-monitor:",
}


@dataclass(frozen=True, slots=True)
class Install:
    """How this copy was installed, and what that allows."""

    kind: InstallKind
    # What starts the app again after it exits, from MARKTPLAATS_MONITOR_SUPERVISED.
    supervisor: str | None
    # The uv or pipx that upgrades it, when one was found.
    tool: Path | None = None
    # The uv tool environment and the folder its command lives in, so the upgrade lands
    # on this copy even if uv's own defaults point somewhere else.
    tool_env: Mapping[str, str] = field(default_factory=dict)
    windows: bool = False
    # The environment's interpreter, which reads what version is on disk after an upgrade.
    python: Path = field(default_factory=lambda: Path(sys.executable))

    @property
    def upgrades_from_launcher(self) -> bool:
        """Windows: the launcher upgrades while the app is stopped (see the module doc)."""
        return self.supervisor == "windows-launcher" and self.kind is InstallKind.UV_TOOL

    @property
    def can_upgrade(self) -> bool:
        """Whether the dashboard can install a release for this copy."""
        if self.upgrades_from_launcher:
            return True
        if self.kind not in {InstallKind.UV_TOOL, InstallKind.PIPX} or self.tool is None:
            return False
        # Unsupervised on Windows: its own files are locked, and nothing would upgrade them.
        return not self.windows

    @property
    def restarts_itself(self) -> bool:
        return self.supervisor is not None

    @property
    def can_update_automatically(self) -> bool:
        """Unattended means installed and running again with nobody there to restart it."""
        return self.can_upgrade and self.restarts_itself

    @property
    def manual_command(self) -> str:
        return _MANUAL[self.kind]

    @property
    def manual_hint(self) -> str:
        return _MANUAL_HINT[self.kind]

    def upgrade_command(self) -> list[str]:
        if self.tool is None:
            raise RuntimeError("no uv or pipx was found to run the upgrade with")
        if self.kind is InstallKind.PIPX:
            return [str(self.tool), "upgrade", PACKAGE]
        return [str(self.tool), "tool", "upgrade", PACKAGE, "--no-progress"]


# Package managers' folders, for a uv or pipx that came from Homebrew.
SYSTEM_BINS = (Path("/opt/homebrew/bin"), Path("/usr/local/bin"))


def _locate(
    name: str, first: list[Path], environ: Mapping[str, str], system_bins: tuple[Path, ...]
) -> Path | None:
    """The first of `first` that exists, then `name` on PATH, then in `system_bins`.

    The installers' services start with a bare PATH (launchd's is /usr/bin:/bin...), which
    is why the folders the installers use come before PATH, and Homebrew's after it.
    """
    for candidate in first:
        if candidate.is_file():
            return candidate
    if found := shutil.which(name, path=environ.get("PATH")):
        return Path(found)
    for folder in system_bins:
        if (folder / name).is_file():
            return folder / name
    return None


def _find_uv(
    environ: Mapping[str, str], home: Path, windows: bool, system_bins: tuple[Path, ...]
) -> Path | None:
    exe = "uv.exe" if windows else "uv"
    first = [Path(environ["UV"])] if environ.get("UV") else []
    first += [
        Path(environ[var]) / exe for var in ("UV_INSTALL_DIR", "XDG_BIN_HOME") if environ.get(var)
    ]
    # Where uv's own installer, and so both of ours, puts it; then where cargo does.
    first += [home / ".local" / "bin" / exe, home / ".cargo" / "bin" / exe]
    return _locate(exe, first, environ, system_bins)


def _find_pipx(
    environ: Mapping[str, str], home: Path, windows: bool, system_bins: tuple[Path, ...]
) -> Path | None:
    exe = "pipx.exe" if windows else "pipx"
    return _locate(exe, [home / ".local" / "bin" / exe], environ, system_bins)


def _receipt_bin_dir(prefix: Path) -> Path | None:
    """The folder uv put the `marktplaats-monitor` command in, from the tool's receipt."""
    try:
        receipt = tomllib.loads((prefix / "uv-receipt.toml").read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return None
    for entry in receipt.get("tool", {}).get("entrypoints", []):
        path = entry.get("install-path") if isinstance(entry, dict) else None
        if isinstance(path, str) and entry.get("name") == PACKAGE:
            return Path(path).parent
    return None


def _kind(prefix: Path, package_dir: Path, container: bool) -> InstallKind:
    if container:
        return InstallKind.DOCKER
    # Both tools leave a file in the root of the environment they made.
    if (prefix / "uv-receipt.toml").is_file():
        return InstallKind.UV_TOOL
    if (prefix / "pipx_metadata.json").is_file():
        return InstallKind.PIPX
    # src/marktplaats_monitor inside a git checkout: an editable install or `uv run`.
    root = package_dir.parent.parent
    if (root / ".git").exists() and (root / "pyproject.toml").is_file():
        return InstallKind.SOURCE
    # uvx runs from a throwaway environment in uv's cache.
    if "archive-v0" in prefix.parts:
        return InstallKind.UVX
    return InstallKind.OTHER


def detect(
    settings: Settings,
    *,
    prefix: Path | None = None,
    package_dir: Path | None = None,
    container: bool | None = None,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
    windows: bool | None = None,
    system_bins: tuple[Path, ...] | None = None,
) -> Install:
    """Work out how this copy was installed. The keywords exist for tests."""
    prefix = prefix or Path(sys.prefix)
    environ = os.environ if environ is None else environ
    home = home or Path.home()
    windows = sys.platform == "win32" if windows is None else windows
    if system_bins is None:
        system_bins = () if windows else SYSTEM_BINS
    kind = _kind(
        prefix,
        package_dir or Path(__file__).resolve().parents[2],
        in_container() if container is None else container,
    )
    tool: Path | None = None
    tool_env: dict[str, str] = {}
    if kind is InstallKind.UV_TOOL:
        tool = _find_uv(environ, home, windows, system_bins)
        tool_env["UV_TOOL_DIR"] = str(prefix.parent)
        if (bin_dir := _receipt_bin_dir(prefix)) is not None:
            tool_env["UV_TOOL_BIN_DIR"] = str(bin_dir)
    elif kind is InstallKind.PIPX:
        tool = _find_pipx(environ, home, windows, system_bins)
        # venvs/marktplaats-monitor inside PIPX_HOME.
        tool_env["PIPX_HOME"] = str(prefix.parent.parent)
    return Install(
        kind=kind,
        supervisor=settings.supervised,
        tool=tool,
        tool_env=tool_env,
        windows=windows,
    )


def how_to_update(install: Install, *, auto_update: bool) -> str:
    """One sentence on how this copy gets a new version, for alerts, the CLI and agents."""
    if auto_update and install.can_update_automatically:
        return "It installs itself tonight between 4 and 5."
    if install.can_upgrade:
        return "Open the dashboard and click Update now."
    return f"To update, run: {install.manual_command}"
