"""How bytes get to Marktplaats and back.

Everything above this file works against the `Transport` protocol, which is what makes the
HTTP client a swappable detail. Plain httpx over HTTP/2 is the default: measured in December
2026, Marktplaats' CloudFront firewall did not fingerprint TLS or headers at normal rates,
and every client tried (httpx, curl, curl_cffi, HTTP/1.1 and 2) got the same answers. Should
that change, `CurlCffiTransport` presents a browser's TLS handshake instead, and nothing
else in the codebase has to know.

Marktplaats needs no cookies and no session, so none are kept: every request stands alone.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

import httpx

Method = Literal["GET", "POST"]
# Repeated keys matter here (`attributesById[]=30&attributesById[]=31`), so params are pairs.
Params = list[tuple[str, str]]


@dataclass(frozen=True, slots=True)
class Response:
    """Just the parts of a response this app cares about.

    `url` is where the request ended up after redirects, which is how a short share link
    (link.marktplaats.nl/...) turns into the page it stands for.
    """

    status_code: int
    text: str
    headers: dict[str, str]
    url: str

    def json(self) -> Any:
        return json.loads(self.text)


class TransportError(Exception):
    """The request never produced a response: DNS, TLS, timeout, connection reset."""

    @classmethod
    def from_exception(cls, exc: Exception) -> TransportError:
        """Wrap the client's own error, never with an empty message.

        httpx's timeouts carry none, which leaves "error": "" in the log and nothing a
        person can act on in the dashboard.
        """
        return cls(str(exc) or f"{type(exc).__name__} (no details given)")


@runtime_checkable
class Transport(Protocol):
    """The whole surface the rest of the app needs from an HTTP client."""

    async def request(
        self,
        method: Method,
        url: str,
        *,
        headers: dict[str, str],
        params: Params | None = None,
        follow_redirects: bool = False,
    ) -> Response: ...

    async def aclose(self) -> None: ...


class HttpxTransport:
    """The default client.

    One connection pool for the process, so TLS handshakes and HTTP/2 connections are
    reused rather than rebuilt on every check: with a search every few seconds, the
    handshake would otherwise be most of the latency.
    """

    def __init__(self, timeout: float = 15.0, proxy: str | None = None) -> None:
        self._client = httpx.AsyncClient(
            http2=True, timeout=timeout, proxy=proxy, follow_redirects=False
        )

    async def request(
        self,
        method: Method,
        url: str,
        *,
        headers: dict[str, str],
        params: Params | None = None,
        follow_redirects: bool = False,
    ) -> Response:
        try:
            response = await self._client.request(
                method,
                url,
                headers=headers,
                params=tuple(params or ()),  # a tuple: httpx's list type is invariant
                follow_redirects=follow_redirects,
            )
        except httpx.HTTPError as exc:
            raise TransportError.from_exception(exc) from exc
        return Response(
            status_code=response.status_code,
            text=response.text,
            headers={k.lower(): v for k, v in response.headers.items()},
            url=str(response.url),
        )

    async def aclose(self) -> None:
        await self._client.aclose()


class CurlCffiTransport:
    """Optional client that reproduces a real browser's TLS handshake.

    Only worth reaching for if plain requests start coming back 403 while the same search
    loads fine in your browser. Needs the `impersonate` extra.
    """

    def __init__(
        self, timeout: float = 15.0, proxy: str | None = None, impersonate: str = "chrome"
    ) -> None:
        try:
            from curl_cffi import requests as curl_requests  # noqa: PLC0415
        except ImportError as exc:  # pragma: no cover - depends on optional install
            raise RuntimeError(
                "MARKTPLAATS_MONITOR_HTTP_IMPERSONATE is on but curl_cffi is not installed. "
                "Install it with: uv sync --extra impersonate"
            ) from exc

        self._session = curl_requests.AsyncSession(
            timeout=timeout, proxy=proxy, impersonate=impersonate
        )

    async def request(
        self,
        method: Method,
        url: str,
        *,
        headers: dict[str, str],
        params: Params | None = None,
        follow_redirects: bool = False,
    ) -> Response:  # pragma: no cover - needs the optional curl_cffi install
        try:
            response = await self._session.request(
                method, url, headers=headers, params=params, allow_redirects=follow_redirects
            )
        except Exception as exc:  # curl_cffi raises its own error hierarchy
            raise TransportError.from_exception(exc) from exc
        return Response(
            status_code=response.status_code,
            text=response.text,
            headers={k.lower(): v for k, v in response.headers.items() if v is not None},
            url=str(response.url),
        )

    async def aclose(self) -> None:  # pragma: no cover - needs the optional curl_cffi install
        await self._session.close()


@dataclass
class MockTransport:
    """Replays responses from disk.

    Used by `FETCH_MODE=mock`, so you can develop the dashboard or an alert against a
    recorded search (or a recorded 403) without touching the real site.

    A scenario directory holds JSON files describing responses, one per kind of request:
    `search.json` (/lrp/api/search), `listing.json` (the app's listing endpoint),
    `seller.json` (seller profile) and `page.json` (any other page). Each holds
    `{"status": 200, "headers": {...}, "body": ...}`, or a list of those, in which case
    successive calls walk through it and the last entry repeats.
    """

    scenario_dir: Path
    _cursors: dict[str, int] = field(default_factory=dict)

    async def request(
        self,
        method: Method,
        url: str,
        *,
        headers: dict[str, str],
        params: Params | None = None,
        follow_redirects: bool = False,
    ) -> Response:
        del method, headers, params, follow_redirects
        name = _scenario_name(url)
        path = self.scenario_dir / f"{name}.json"
        if not path.exists():
            raise TransportError(f"mock scenario has no {path.name} for {url}")

        payload = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(payload, list):
            index = min(self._cursors.get(name, 0), len(payload) - 1)
            self._cursors[name] = index + 1
            payload = payload[index]

        body = payload.get("body", "")
        return Response(
            status_code=int(payload.get("status", 200)),
            text=body if isinstance(body, str) else json.dumps(body),
            headers={k.lower(): v for k, v in payload.get("headers", {}).items()},
            url=url,
        )

    async def aclose(self) -> None:
        return None


def _scenario_name(url: str) -> str:
    for marker, name in (
        ("/lrp/api/search", "search"),
        ("/app/vip/", "listing"),
        ("/v/api/seller-profile/", "seller"),
    ):
        if marker in url:
            return name
    return "page"


def build_transport(
    *, impersonate: bool, timeout: float, proxy: str | None = None, mock_dir: Path | None = None
) -> Transport:
    """Pick the client to use, given how the app is configured."""
    if mock_dir is not None:
        return MockTransport(scenario_dir=mock_dir)
    if impersonate:
        return CurlCffiTransport(timeout=timeout, proxy=proxy)
    return HttpxTransport(timeout=timeout, proxy=proxy)
