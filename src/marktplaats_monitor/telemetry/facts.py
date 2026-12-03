"""The facts reported with each start and each daily heartbeat.

`environment` describes the computer and how marktplaats-monitor was installed and set up;
`snapshot` describes what it is set to do. Both are counts, yes-or-no answers and values
from fixed lists: how many searches check every 5 seconds, not what they look for; which
kinds of filter are in use, not their values; how many destinations of each kind, not
where they point.
"""

from __future__ import annotations

import contextlib
import os
import platform
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from marktplaats_monitor import __version__, managed
from marktplaats_monitor.config import Settings, in_container
from marktplaats_monitor.db import Repo
from marktplaats_monitor.db.models import Search
from marktplaats_monitor.engine.update.detect import Install
from marktplaats_monitor.engine.update.releases import is_newer, latest_version


def _bracket(value: float, edges: tuple[float, ...], unit: str) -> str:
    """`value` as a range (2-4GB) rather than the exact figure."""
    low = 0.0
    for edge in edges:
        if value < edge:
            return f"{low:g}-{edge:g}{unit}"
        low = edge
    return f"{low:g}+{unit}"


def _memory_gb() -> float | None:
    with contextlib.suppress(AttributeError, ValueError, OSError):
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1024**3
    return None


def _read(path: str) -> str | None:
    with contextlib.suppress(OSError, UnicodeDecodeError):
        return Path(path).read_text(encoding="utf-8", errors="replace").strip("\x00\n ")
    return None


def device() -> str | None:
    """The kind of machine, when it is one people choose to run this on."""
    model = _read("/proc/device-tree/model") or ""
    if model.startswith("Raspberry Pi"):
        # "Raspberry Pi 4 Model B Rev 1.4" -> "Raspberry Pi 4"
        return " ".join(model.split()[:3])
    if Path("/etc/synoinfo.conf").exists() or Path("/etc.defaults/VERSION").exists():
        return "Synology"
    if Path("/etc/unraid-version").exists():
        return "Unraid"
    if Path("/etc/config/qpkg.conf").exists():
        return "QNAP"
    if "microsoft" in platform.release().lower():
        return "WSL"
    return None


def operating_system() -> dict[str, Any]:
    system = platform.system()
    facts: dict[str, Any] = {"os": {"Darwin": "macOS"}.get(system, system)}
    if system == "Darwin":
        facts["os_version"] = platform.mac_ver()[0]
    elif system == "Windows":
        facts["os_version"] = platform.version()
    elif system == "Linux":
        with contextlib.suppress(OSError):
            release = platform.freedesktop_os_release()
            facts["distro"] = release.get("ID")
            facts["os_version"] = release.get("VERSION_ID")
    return facts


async def environment(settings: Settings, repo: Repo, install: Install) -> dict[str, Any]:
    """The computer, the install, and how the app around the searches is set up."""
    prefs = await repo.settings.get()
    latest = await latest_version(repo)
    memory = _memory_gb()
    db_mb: str | None = None
    with contextlib.suppress(OSError):
        db_mb = _bracket(settings.db_path.stat().st_size / 1024**2, (1, 10, 50, 200, 1000), "MB")
    password = settings.web_auth_token is not None
    if not password and settings.web_enabled:
        from marktplaats_monitor.web import security  # noqa: PLC0415 - FastAPI only when it runs

        password = await security.password_required(settings, repo)
    return {
        **operating_system(),
        "arch": platform.machine().lower(),
        "python": platform.python_version(),
        "install": install.kind.value,
        "supervisor": install.supervisor,
        "container": in_container(),
        "machine": device(),
        "cpus": os.cpu_count(),
        "memory": _bracket(memory, (1, 2, 4, 8, 16, 32), "GB") if memory else None,
        "database": db_mb,
        "timezone": prefs.timezone or settings.timezone,
        "theme": prefs.theme,
        "impersonate": settings.http_impersonate,
        "proxy": settings.proxy is not None,
        "requests_per_s": settings.max_requests_per_s,
        "web": settings.web_enabled,
        "phone_access": await managed.phone_access(repo),
        "password": password,
        "public_url": settings.web_public_url is not None,
        "telegram_bot": await managed.telegram_token(settings, repo) is not None,
        "update_check": prefs.update_check,
        "auto_update": prefs.auto_update,
        "can_update_itself": install.can_update_automatically,
        "update_available": is_newer(latest),
        "latest_version": latest,
        "healthcheck": prefs.healthcheck_url is not None,
        "onboarded": prefs.onboarded,
    }


_FILTERS: dict[str, Callable[[Search], bool]] = {
    "include_terms": lambda s: bool(s.filters.include_terms),
    "exclude_terms": lambda s: bool(s.filters.exclude_terms),
    "description_scope": lambda s: (
        "description" in (s.filters.include_scope + s.filters.exclude_scope)
    ),
    "regex": lambda s: s.filters.regex is not None,
    "min_price": lambda s: s.filters.min_price_cents is not None,
    "max_price": lambda s: s.filters.max_price_cents is not None,
    "price_types": lambda s: bool(s.filters.price_types),
    "skip_business": lambda s: s.filters.skip_business,
    "skip_promoted": lambda s: s.filters.skip_promoted,
    "keep_reserved": lambda s: not s.filters.skip_reserved,
    "keep_wanted": lambda s: not s.filters.skip_wanted,
    "require_photos": lambda s: s.filters.require_photos,
    "max_distance": lambda s: s.filters.max_distance_m is not None,
    "seller_min_age": lambda s: s.filters.seller_min_age_days is not None,
    "skip_with_bids": lambda s: s.filters.skip_with_bids,
    "deal_only": lambda s: s.filters.deal_only_pct is not None,
    "quiet_hours": lambda s: s.filters.quiet_start is not None,
    "tags": lambda s: bool(s.tags),
    "notes": lambda s: bool(s.notes),
    "muted": lambda s: s.muted_until is not None,
}

# Which parts of Marktplaats' own search a search uses, by name (never their values).
_SPEC_PARTS: dict[str, Callable[[Search], bool]] = {
    "query": lambda s: s.spec.query is not None,
    "category": lambda s: s.spec.l1_category_id is not None,
    "subcategories": lambda s: bool(s.spec.l2_category_ids),
    "attributes": lambda s: bool(s.spec.attributes_by_id or s.spec.attributes_by_key),
    "ranges": lambda s: bool(s.spec.ranges),
    "postcode": lambda s: s.spec.postcode is not None,
    "seller": lambda s: bool(s.spec.seller_ids),
}


def _searches(searches: list[Search]) -> dict[str, Any]:
    active = [s for s in searches if not s.paused]
    filters: Counter[str] = Counter()
    parts: Counter[str] = Counter()
    for search in searches:
        filters.update(name for name, used in _FILTERS.items() if used(search))
        parts.update(name for name, used in _SPEC_PARTS.items() if used(search))
    return {
        "searches": len(searches),
        "searches_paused": len(searches) - len(active),
        "intervals": dict(Counter(str(s.interval_s) for s in active)),
        "sites": sorted({s.site for s in searches}),
        "shared_requests": len(active) - len({s.spec_key for s in active}),
        "quiet_mode": dict(
            Counter(s.filters.quiet_mode for s in searches if s.filters.quiet_start)
        ),
        "ai_mode": dict(Counter(s.ai_mode for s in searches if s.ai_mode != "off")),
        "filters": dict(filters),
        "spec": dict(parts),
    }


async def snapshot(repo: Repo, *, timezone: str) -> dict[str, Any]:
    """What the app is set to do: searches, destinations and watches, as counts."""
    searches = await repo.searches.all()
    destinations = await repo.destinations.all()
    watches = await repo.watches.all()
    totals = await repo.stats.totals(ZoneInfo(timezone))
    return {
        **_searches(searches),
        "destinations": dict(Counter(d.kind for d in destinations if d.active)),
        "destinations_off": sum(1 for d in destinations if not d.active),
        # The All photos look, new and still being tried out: is anyone using it?
        "telegram_all_photos": sum(
            1
            for d in destinations
            if d.active and d.kind == "telegram" and d.config.get("style") == "gallery"
        ),
        "status_alerts": sum(1 for d in destinations if d.notify_status),
        "watches": dict(Counter(w.kind for w in watches if w.active)),
        "blocked_sellers": totals.blocked_sellers,
        "finds": totals.listings_found,
        "alerts_sent": totals.notifications_sent,
    }


def base_properties(install: Install) -> dict[str, Any]:
    """Sent with every event, so any one of them can be split by version or system."""
    return {
        "version": __version__,
        "install": install.kind.value,
        "os": operating_system()["os"],
        "arch": platform.machine().lower(),
    }
