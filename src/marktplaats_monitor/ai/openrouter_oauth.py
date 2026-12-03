"""Connecting OpenRouter with one click: the OAuth PKCE flow for a local app.

Per openrouter.ai/docs/use-cases/oauth-pkce (checked 2026-12-03): no app registration,
and localhost callbacks work on any port. The dashboard:

1. calls `start()` and keeps the returned `PendingAuth` (by its `state`) in memory;
2. sends the browser to `pending.url`, where the user signs in and authorises a key;
3. receives `GET <callback_url>?code=...&state=...`, looks the pending flow up by `state`;
4. calls `exchange_code()` and saves the key.

Without a callback URL (a Raspberry Pi opened from another computer, where OpenRouter
cannot redirect back to "localhost") OpenRouter shows the code on screen for the user to
paste; `state` is not echoed then, so the dashboard keeps the latest pending flow.

The code is single-use and expires after 10 minutes.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
from typing import Literal
from urllib.parse import urlencode

import httpx
from pydantic import BaseModel, ConfigDict, SecretStr

from marktplaats_monitor.ai.providers import APP_TITLE

AUTH_URL = "https://openrouter.ai/auth"
KEYS_URL = "https://openrouter.ai/api/v1/auth/keys"
# A suggested credit cap for the new key; the user can change it on OpenRouter's page.
DEFAULT_LIMIT_USD = 5.0

Expiration = Literal[
    "1-hour", "1-day", "7-days", "30-days", "90-days", "180-days", "1-year", "never"
]


class OAuthError(Exception):
    """OpenRouter refused the code. `status` 403 means wrong or expired; restart the flow."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"HTTP {status}: {message}")
        self.status = status


class PendingAuth(BaseModel):
    """A flow the user has started but not finished. The verifier never leaves the server."""

    model_config = ConfigDict(frozen=True)

    state: str
    verifier: SecretStr
    url: str
    limit_usd: float | None


def new_verifier() -> str:
    """64 URL-safe random characters (RFC 7636 allows 43 to 128)."""
    return secrets.token_urlsafe(48)


def code_challenge(verifier: str) -> str:
    """S256: base64url of the verifier's SHA-256, without padding."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def auth_url(
    *,
    challenge: str,
    callback_url: str | None,
    state: str | None = None,
    limit_usd: float | None = DEFAULT_LIMIT_USD,
    key_label: str = APP_TITLE,
    expiration: Expiration | None = None,
) -> str:
    """The OpenRouter page the browser opens."""
    params: dict[str, str] = {}
    if callback_url:
        params["callback_url"] = callback_url
    params |= {"code_challenge": challenge, "code_challenge_method": "S256"}
    if state:
        params["state"] = state
    if limit_usd is not None:
        params["limit"] = f"{limit_usd:.2f}"
    params["key_label"] = key_label
    if expiration:
        params["expiration"] = expiration
    return f"{AUTH_URL}?{urlencode(params)}"


def start(callback_url: str | None, *, limit_usd: float | None = DEFAULT_LIMIT_USD) -> PendingAuth:
    """A fresh flow: verifier, state and the URL to send the browser to."""
    verifier = new_verifier()
    state = secrets.token_urlsafe(16)
    return PendingAuth(
        state=state,
        verifier=SecretStr(verifier),
        url=auth_url(
            challenge=code_challenge(verifier),
            callback_url=callback_url,
            state=state if callback_url else None,
            limit_usd=limit_usd,
        ),
        limit_usd=limit_usd,
    )


async def exchange_code(http: httpx.AsyncClient, *, code: str, verifier: SecretStr) -> SecretStr:
    """Trade the callback's code for the user's new API key."""
    response = await http.post(
        KEYS_URL,
        json={
            "code": code,
            "code_verifier": verifier.get_secret_value(),
            "code_challenge_method": "S256",
        },
        timeout=15.0,
    )
    if not response.is_success:
        raise OAuthError(response.status_code, response.text[:200])
    try:
        key = response.json()["key"]
    except (ValueError, KeyError, TypeError) as exc:
        raise OAuthError(response.status_code, "no key in the answer") from exc
    if not isinstance(key, str) or not key:
        raise OAuthError(response.status_code, "no key in the answer")
    return SecretStr(key)
