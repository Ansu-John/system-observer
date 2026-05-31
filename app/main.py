"""FastAPI application factory with lifecycle hooks.

Lifespan sequence
-----------------
**Startup**
1. Create async SQLAlchemy engine and initialise hypertable DDL.
2. Create Redis connection pool.
3. Inject the async session factory into the MCP server module.
4. Register routers and middlewares.

**Shutdown**
1. Close database pool connections.
2. Close Redis connections.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator

from fastapi import FastAPI

from app.cache import setup_redis, teardown_redis
from app.database import connection_manager
from app.mcp.server import set_session_factory
from app.middlewares import register_middlewares
from app.routers import analysis, health, telemetry
from app.settings import settings

# ═══════════════════════════════════════════════════════════════════════
# Lifespan
# ═══════════════════════════════════════════════════════════════════════


@contextlib.asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    """Application lifespan — manages DB, Redis, and MCP lifecycle."""
    # ── Startup ─────────────────────────────────────────────────────────
    async with connection_manager() as engine:
        # Redis
        await setup_redis()

        # Inject session factory into MCP server so tools can open sessions
        from app.database import get_session_factory  # noqa: PLC0415 — late import avoids circular dependencies

        set_session_factory(get_session_factory())

        # Make settings accessible via app.state (for middleware use)
        _app.state.settings = settings
        _app.state.engine = engine

        yield

        # ── Shutdown ────────────────────────────────────────────────────
        await teardown_redis()


# ═══════════════════════════════════════════════════════════════════════
# App factory
# ═══════════════════════════════════════════════════════════════════════


def create_app() -> FastAPI:
    """Build and return a fully configured FastAPI application."""
    app = FastAPI(
        title="System Observer",
        description="Time-Series AI System Observer — LangGraph + FastMCP + TimescaleDB",
        version="1.0.0",
        lifespan=lifespan,
    )

    # Middlewares
    register_middlewares(app)

    # Routers
    app.include_router(health.router)
    app.include_router(telemetry.router)
    app.include_router(analysis.router)

    return app


# ═══════════════════════════════════════════════════════════════════════
# ASGI entry-point (used by uvicorn)
# ═══════════════════════════════════════════════════════════════════════

app = create_app()