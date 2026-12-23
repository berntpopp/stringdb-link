"""HTTP status -> typed-exception mapping for the StringDB client.

These helpers key the raised error on the HTTP status only. The upstream
response BODY is deliberately never read or retained: it is caller-influenceable
(a caller-supplied query can make STRING reflect hostile prose / control code
points into it) and must never enter the exception cause graph, a log record, or
-- via the MCP boundary -- a caller-visible message.
"""

from __future__ import annotations

from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING, NoReturn

from stringdb_link.exceptions import StringDBAPIError, StringDBRateLimitError

if TYPE_CHECKING:
    import httpx


_DEFAULT_RETRY_AFTER = 60


def _retry_after_seconds(value: str | None) -> int:
    """Parse ``Retry-After`` (delta-seconds or HTTP-date); 60 when absent or unusable."""
    if value is None:
        return _DEFAULT_RETRY_AFTER
    try:
        return max(0, int(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except ValueError:
        return _DEFAULT_RETRY_AFTER
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0, int((when - datetime.now(UTC)).total_seconds()))


def raise_rate_limit_error(endpoint: str, response: httpx.Response) -> NoReturn:
    """Raise a rate-limit error, honouring the ``Retry-After`` header."""
    retry_after = _retry_after_seconds(response.headers.get("Retry-After"))
    msg = f"Rate limit exceeded for endpoint {endpoint}"
    raise StringDBRateLimitError(msg, retry_after=retry_after, endpoint=endpoint)


def raise_server_error(endpoint: str, response: httpx.Response) -> NoReturn:
    """Raise a server (5xx) error keyed only by status."""
    msg = f"StringDB server error: {response.status_code}"
    raise StringDBAPIError(msg, status_code=response.status_code, endpoint=endpoint)


def raise_client_error(endpoint: str, response: httpx.Response) -> NoReturn:
    """Raise a client (4xx) error keyed only by status (body never read)."""
    msg = f"StringDB API error: {response.status_code}"
    raise StringDBAPIError(msg, status_code=response.status_code, endpoint=endpoint)
