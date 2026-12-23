"""Main FastAPI application with FastMCP integration.

This module creates the FastAPI application with all routes, middleware,
and MCP integration configured.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastmcp import FastMCP
from fastmcp.server.providers.openapi import MCPType, RouteMap

from . import __version__
from .api.client import StringDBClient
from .api.routes import (
    annotations as annotations_routes,
)
from .api.routes import (
    enrichment,
    health,
    homology,
    identifiers,
    images,
    networks,
)
from .config import settings
from .logging_config import configure_logging, get_logger, log_server_startup
from .mcp.error_passthrough import wrap_structured_error_tools
from .mcp.identifier_mapping import close_shared_client
from .services.stringdb_service import StringDBService

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    """Application lifespan manager."""
    logger = configure_logging()
    log_server_startup(logger, "startup", settings.host, settings.port)

    client = StringDBClient(caller_identity=settings.stringdb_api.caller_identity)
    service = StringDBService(client=client, logger=get_logger("stringdb_api"))
    app.state.stringdb_client = client
    app.state.stringdb_service = service

    try:
        yield
    finally:
        logger.info("Application shutting down")
        await client.close()
        await close_shared_client()
        if hasattr(app.state, "stringdb_client"):
            delattr(app.state, "stringdb_client")
        if hasattr(app.state, "stringdb_service"):
            delattr(app.state, "stringdb_service")


def create_app() -> FastAPI:
    """Create and configure FastAPI application."""
    app = FastAPI(
        title="StringDB-Link",
        description=(
            "High-performance unified API server for STRING protein-protein interaction database"
        ),
        version=__version__,
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    # Add CORS middleware. Credentials default to False (this backend is
    # unauthenticated — no cookies/sessions to carry), and the method list is
    # preserved so GET /health and the REST routes stay reachable. Fail closed
    # on the credentialed-wildcard combination: the CORS spec forbids it and
    # browsers reject it, so it is only ever a footgun.
    cors_origins = settings.cors_allow_origins
    if settings.cors_allow_credentials and "*" in cors_origins:
        raise ValueError(
            "Invalid CORS configuration: allow_credentials=True cannot be "
            "combined with a wildcard ('*') origin. Set CORS__ALLOW_CREDENTIALS "
            "to false or list explicit origins in CORS__ALLOW_ORIGINS."
        )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=settings.cors_allow_credentials,
        allow_methods=settings.cors_allow_methods,
        allow_headers=settings.cors_allow_headers,
    )

    # Include routers
    app.include_router(identifiers.router, prefix="/api", tags=["identifiers"])
    app.include_router(networks.router, prefix="/api", tags=["networks"])
    app.include_router(enrichment.router, prefix="/api", tags=["enrichment"])
    app.include_router(annotations_routes.router, prefix="/api", tags=["annotations"])
    app.include_router(homology.router, prefix="/api", tags=["homology"])
    app.include_router(images.router, prefix="/api", tags=["images"])
    app.include_router(health.router)  # Health router already has /api/health prefix

    # Root endpoint
    @app.get("/")
    async def root() -> dict[str, Any]:
        """Root endpoint with service information."""
        return {
            "name": "StringDB-Link",
            "version": __version__,
            "description": (
                "High-performance unified API server "
                "for STRING protein-protein interaction database"
            ),
            "docs": "/docs",
            "health": "/health",
            "mcp_endpoint": settings.mcp_path,
            "stringdb_api": settings.stringdb_base_url,
        }

    # Root-level health endpoint required by MCP Transport Standard v1 conformance
    # probe (GET /health) and the docker wait-for-health check.
    @app.get("/health")
    async def root_health() -> dict[str, Any]:
        """Minimal health check at root path (MCP conformance probe target)."""
        return {
            "status": "healthy",
            "version": __version__,
            "transport": "streamable-http-stateless",
        }

    return app


def create_mcp_app() -> FastMCP:
    """Create FastMCP server from FastAPI app.

    Tool names are taken verbatim from each route's ``operation_id`` (set in the
    route decorators), so they conform to the GeneFoundry Tool-Naming Standard v1
    (``verb_noun`` snake_case, canonical verb, unprefixed). The gateway adds the
    ``stringdb`` namespace at mount time (tools surface as ``stringdb_<tool>``).
    The CI guard ``tests/unit/test_tool_names.py`` enforces this on every route.
    """
    app = create_app()

    # Route mappings for MCP tools. Everything not excluded becomes a tool, named
    # after its ``operation_id``.
    mcp_route_maps = [
        # Exclude health and monitoring endpoints.
        RouteMap(pattern=r"^/api/health.*$", mcp_type=MCPType.EXCLUDE),
        RouteMap(pattern=r"^/health$", mcp_type=MCPType.EXCLUDE),
        # Exclude root and docs endpoints.
        RouteMap(pattern=r"^/$", mcp_type=MCPType.EXCLUDE),
        RouteMap(pattern=r"^/docs$", mcp_type=MCPType.EXCLUDE),
        RouteMap(pattern=r"^/openapi.json$", mcp_type=MCPType.EXCLUDE),
        RouteMap(pattern=r"^/redoc$", mcp_type=MCPType.EXCLUDE),
        RouteMap(pattern=r"^/api/version$", mcp_type=MCPType.EXCLUDE),
        # Exclude single-identifier GET convenience routes: they duplicate the
        # list-based POST tools and are not part of the curated MCP surface.
        RouteMap(pattern=r"^/api/identifiers/resolve/[^/]+$", mcp_type=MCPType.EXCLUDE),
        RouteMap(pattern=r"^/api/networks/interactions/[^/]+$", mcp_type=MCPType.EXCLUDE),
        RouteMap(pattern=r"^/api/networks/partners/[^/]+$", mcp_type=MCPType.EXCLUDE),
        # Exclude raw bulk-download routes: non-canonical verb, poor MCP
        # ergonomics, and redundant with the JSON tools.
        RouteMap(pattern=r"^/api/homology/scores/download$", mcp_type=MCPType.EXCLUDE),
        RouteMap(pattern=r"^/api/homology/best-hits/download$", mcp_type=MCPType.EXCLUDE),
        # Exclude the binary image download: it returns raw bytes (image/png,
        # image/svg+xml) that cannot ride inside a structured MCP envelope. The MCP
        # surface uses /api/images/network/json (operation_id get_network_image),
        # which base64-encodes the image into the envelope.
        RouteMap(pattern=r"^/api/images/network$", mcp_type=MCPType.EXCLUDE),
    ]

    # Create FastMCP instance. mask_error_details=True keeps internal exception
    # text out of MCP error responses (Container & Deployment Hardening Standard
    # v1): callers get a generic message, not stack/internal detail.
    #
    # mcp_component_fn wraps every generated OpenAPI tool so its output is a
    # GeneFoundry Response-Envelope Standard v1 flat banner (success) or flat
    # in-band error frame (failure) — see stringdb_link.mcp.error_passthrough.
    # This reshapes only the MCP surface; the FastAPI/REST routes are untouched.
    # ``version`` is forwarded via ``from_fastapi(**settings)`` to the underlying
    # ``FastMCP(version=...)`` so ``initialize`` advertises the package version in
    # ``serverInfo.version`` (not the FastMCP framework version). Single-sourced
    # from ``stringdb_link.__version__`` (installed metadata).
    mcp = FastMCP.from_fastapi(
        app=app,
        name=settings.mcp_server_name,
        version=__version__,
        route_maps=mcp_route_maps,
        mask_error_details=True,
        mcp_component_fn=wrap_structured_error_tools,
        # Tool-Surface Budget Standard v1 Rule 4: do not inline $defs/$ref at every
        # use site. Free and safe (0 input schemas carry a $ref); trims the surface
        # a warm client re-sends on every request.
        dereference_schemas=False,
    )

    # FastMCP-core not-found reflection guard (Response-Envelope v1.1 fast-follow):
    # core echoes the caller's OWN requested tool name / resource URI / prompt name
    # (with any control/zero-width/bidi/NUL code points) to the caller and to logs
    # BEFORE backend middleware runs. NotFoundGuard preflights the tool NAME
    # (unknown -> fixed name-free envelope) and fixes the on_read_resource boundary;
    # added FIRST so it is the OUTERMOST middleware. install_validation_log_filter
    # scrubs FastMCP-core / MCP-SDK validation logs; install_protocol_error_handler
    # is the outermost backstop on the raw CallTool/ReadResource/GetPrompt handlers
    # (the only layer covering the unknown-prompt caller echo). See notfound_guard.py.
    from .mcp.notfound_guard import (
        NotFoundGuard,
        install_protocol_error_handler,
        install_validation_log_filter,
    )

    mcp.add_middleware(NotFoundGuard())
    install_validation_log_filter()
    # Installed AFTER from_fastapi has registered every tool/resource/prompt handler.
    install_protocol_error_handler(mcp)
    return mcp


# Create application instances
app = create_app()

# Create MCP app conditionally to avoid schema generation issues
try:
    mcp_app: FastMCP[Any] | None = create_mcp_app()
except Exception as e:
    import warnings

    warnings.warn(f"MCP app creation failed: {e}", UserWarning, stacklevel=2)
    mcp_app = None
