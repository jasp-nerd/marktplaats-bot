"""What can go wrong when talking to Marktplaats.

These are separate types because each one calls for a different response, and conflating
them is how the other tools in this space ended up retrying their way into longer blocks.
"""

from __future__ import annotations


class MarketError(Exception):
    """Base class for everything in this module.

    Carries the HTTP status when there was one, so a diagnosis can say what Marktplaats
    actually answered rather than guessing from the type.
    """

    def __init__(self, message: str = "", *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class BlockedError(MarketError):
    """Marktplaats (its CloudFront firewall) is refusing this address, not this request.

    Measured: a burst far above normal use gets a CloudFront 403 for about 15 seconds. The
    only useful response is to stop asking for a while, then come back slower.
    """

    def __init__(self, message: str = "", *, retry_after: float | None = None) -> None:
        super().__init__(message, status_code=403)
        self.retry_after = retry_after


class RateLimitedError(MarketError):
    """Too many requests (HTTP 429). Marktplaats may say how long to wait."""

    def __init__(self, retry_after: float | None = None) -> None:
        self.retry_after = retry_after
        wait = f" for {retry_after:.0f}s" if retry_after else ""
        super().__init__(f"rate limited{wait}", status_code=429)


class MalformedResponseError(MarketError):
    """A 200 that is not the payload we expect.

    Worth its own type: it usually means the response shape changed, which needs a code
    fix, not a retry.
    """


class ApiChangedError(MalformedResponseError):
    """An endpoint we rely on moved or was removed. Needs a new version of this app."""


class InvalidSearchError(MarketError):
    """The search itself cannot work: Marktplaats refused its parameters (HTTP 400, or 204
    for a search with neither words nor a category), or a pasted link is not a search.

    Permanent: asking again with the same filters gets the same answer, so the search is
    paused with this message instead of being retried every few seconds.

    `reason` is a stable code for the interface to translate ("listing_link",
    "not_marktplaats", "no_words_or_category", "unknown_category", "bad_range",
    "needs_online", "not_a_search", "empty", "refused"); the message is the English
    fallback.
    """

    def __init__(
        self, message: str = "", *, status_code: int | None = None, reason: str = "refused"
    ) -> None:
        super().__init__(message, status_code=status_code)
        self.reason = reason


class NetworkError(MarketError):
    """The request never completed. Almost always transient."""
