"""Tests for lifespan-managed StringDBClient/StringDBService singletons (C1)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from stringdb_link.api.client import StringDBClient
from stringdb_link.app import create_app
from stringdb_link.services.stringdb_service import StringDBService


def test_lifespan_shares_singleton_and_preserves_cache_hits_across_requests() -> None:
    """Repeated HTTP requests reuse the lifespan singleton and hit the service cache."""
    app = create_app()
    with TestClient(app) as client:
        state_client = app.state.stringdb_client
        state_service = app.state.stringdb_service
        assert isinstance(state_client, StringDBClient)
        assert isinstance(state_service, StringDBService)
        assert state_service.client is state_client

        # Ensure a clean cache and stub upstream HTTP on the singleton client.
        state_service._cached_resolve_identifiers.cache_clear()
        mock_get_ids = AsyncMock(
            return_value=[
                {
                    "queryIndex": 0,
                    "stringId": "9606.ENSP00000269305",
                    "ncbiTaxonId": 9606,
                    "taxonName": "Homo sapiens",
                    "preferredName": "TP53",
                    "annotation": "Cellular tumor antigen p53",
                }
            ]
        )
        state_client.get_string_ids = mock_get_ids  # type: ignore[method-assign]

        first = client.post("/api/identifiers/resolve", json={"identifiers": ["TP53"]})
        second = client.post("/api/identifiers/resolve", json={"identifiers": ["TP53"]})

        assert first.status_code == 200
        assert second.status_code == 200
        # Second request must hit the singleton service's cache instead of calling upstream again.
        assert mock_get_ids.await_count == 1

    # On shutdown, lifespan closes the client and clears app.state.
    assert not hasattr(app.state, "stringdb_client")
    assert not hasattr(app.state, "stringdb_service")


@pytest.mark.asyncio
async def test_lifespan_closes_client_on_shutdown() -> None:
    """Lifespan exit must await StringDBClient.close()."""
    app = create_app()
    async with app.router.lifespan_context(app):
        client = app.state.stringdb_client
        await client._ensure_client()
        http_client = client._client
        assert http_client is not None
        assert not http_client.is_closed

    assert http_client.is_closed
    assert client._client is None


def test_npm_compose_declares_allowed_origins() -> None:
    """docker-compose.npm.yml declares the unprefixed ALLOWED_ORIGINS setting."""
    text = Path("docker/docker-compose.npm.yml").read_text()
    assert "ALLOWED_ORIGINS: '[\"https://stringdb-link.genefoundry.org\"]'" in text
