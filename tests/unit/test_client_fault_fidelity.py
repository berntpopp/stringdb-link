"""The client reports the fault it classified: type, status, Retry-After and counters."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from stringdb_link.api.client import StringDBClient
from stringdb_link.app import app, lifespan
from stringdb_link.config import settings
from stringdb_link.exceptions import (
    StringDBAPIError,
    StringDBRateLimitError,
    StringDBTimeoutError,
    fault_status,
)
from stringdb_link.mcp import identifier_mapping
from stringdb_link.utils.caching import CacheManager

Handler = Callable[[httpx.Request], httpx.Response]


async def _fault(handler: Handler) -> tuple[StringDBClient, Exception]:
    client = StringDBClient(max_retries=1)
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with (
        patch("stringdb_link.api.client.asyncio.sleep", AsyncMock()),
        pytest.raises(Exception) as info,
    ):
        await client._make_request("network", {})
    await client.close()
    return client, info.value


async def test_client_error_keeps_its_status() -> None:
    client, exc = await _fault(lambda _r: httpx.Response(400))
    assert isinstance(exc, StringDBAPIError)
    assert exc.status_code == 400
    assert fault_status(exc) == 400  # the caller's input, not an outage
    assert client.failed_requests == client.total_requests == 1


async def test_rate_limit_keeps_type_and_retry_after() -> None:
    _, exc = await _fault(lambda _r: httpx.Response(429, headers={"Retry-After": "7"}))
    assert isinstance(exc, StringDBRateLimitError)
    assert exc.retry_after == 7


async def test_http_date_retry_after_is_understood() -> None:
    when = format_datetime(datetime.now(UTC) + timedelta(seconds=90), usegmt=True)
    _, exc = await _fault(lambda _r: httpx.Response(429, headers={"Retry-After": when}))
    assert isinstance(exc, StringDBRateLimitError)
    assert exc.retry_after is not None
    assert 80 <= exc.retry_after <= 90


async def test_unusable_retry_after_falls_back() -> None:
    _, exc = await _fault(lambda _r: httpx.Response(429, headers={"Retry-After": "soon"}))
    assert isinstance(exc, StringDBRateLimitError)
    assert exc.retry_after == 60


async def test_timeout_on_a_retry_stays_a_timeout() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503)
        raise httpx.ReadTimeout("slow", request=request)

    client, exc = await _fault(handler)
    assert isinstance(exc, StringDBTimeoutError)
    assert client.failed_requests == client.total_requests == 2


async def test_sustained_success_never_exceeds_the_configured_rate() -> None:
    client = StringDBClient(rate_limit_per_second=1.0)
    for _ in range(200):
        await client.rate_limiter.on_success()
    assert client.rate_limiter.rate <= 1.0


async def test_user_agent_setting_is_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings.stringdb_api, "user_agent", "probe/9")
    client = StringDBClient()
    await client._ensure_client()
    assert client._client is not None
    assert client._client.headers["User-Agent"] == "probe/9"
    await client.close()


async def test_clear_all_caches_drops_cached_values() -> None:
    manager = CacheManager()
    calls = 0

    @manager.cached(maxsize=4, ttl=60)
    async def fetch(key: str) -> str:
        nonlocal calls
        calls += 1
        return key

    await fetch("a")
    await fetch("a")
    assert calls == 1
    await manager.clear_all_caches()
    await fetch("a")
    assert calls == 2


async def test_shutdown_closes_the_identifier_mapping_client() -> None:
    async with lifespan(app):
        shared = identifier_mapping._shared_client()
        await shared._ensure_client()
        assert shared._client is not None
    assert shared._client is None
    assert identifier_mapping._client is None
