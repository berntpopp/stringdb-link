"""FastAPI dependencies for StringDB-Link routes.

This module provides dependency injection for common services
and utilities used across route handlers.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import Depends, Request

from stringdb_link.api.client import StringDBClient
from stringdb_link.config import Settings, get_settings
from stringdb_link.logging_config import get_logger
from stringdb_link.services.stringdb_service import StringDBService

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from structlog.typing import FilteringBoundLogger


async def get_stringdb_client(request: Request) -> AsyncGenerator[StringDBClient]:
    """Dependency to get StringDB client instance.

    Reuses the lifespan-managed singleton on ``app.state`` when available,
    falling back to a request-scoped client for direct unit tests run without
    entering the ASGI lifespan.
    """
    state_client = getattr(request.app.state, "stringdb_client", None)
    if isinstance(state_client, StringDBClient):
        yield state_client
        return

    settings = get_settings()
    client = StringDBClient(caller_identity=settings.stringdb_api.caller_identity)
    try:
        yield client
    finally:
        await client.close()


def get_settings_dependency() -> Settings:
    """Dependency to get application settings.

    Returns:
        Application settings instance
    """
    return get_settings()


def get_logger_dependency() -> FilteringBoundLogger:
    """Dependency to get logger instance.

    Returns:
        Structured logger instance
    """
    return get_logger("stringdb_api")


# Type aliases for cleaner route signatures
StringDBClientDep = Depends(get_stringdb_client)
SettingsDep = Depends(get_settings_dependency)
LoggerDep = Depends(get_logger_dependency)


async def get_stringdb_service(
    request: Request,
    client: StringDBClient = StringDBClientDep,
    logger: FilteringBoundLogger = LoggerDep,
) -> StringDBService:
    """Dependency to get StringDB service instance.

    Reuses the lifespan-managed singleton on ``app.state`` when initialized and
    wired to the same client, so instance-keyed caches persist across requests.
    """
    state_service = getattr(request.app.state, "stringdb_service", None)
    if isinstance(state_service, StringDBService) and state_service.client is client:
        return state_service
    return StringDBService(client=client, logger=logger)


StringDBServiceDep = Depends(get_stringdb_service)
