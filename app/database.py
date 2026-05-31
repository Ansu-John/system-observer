"""Async database engine, session factory, and lifecycle helpers.

Usage
-----
    engine = await create_engine()
    async with get_session(engine) as session:
        result = await session.execute(...)

For the application lifespan use :func:`connection_manager` which handles
initialisation (table creation / hypertable DDL) and clean disposal.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator

import orjson
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.models import Base
from app.settings import settings

# Module-level singletons (set up during lifespan)
_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


# ═══════════════════════════════════════════════════════════════════════
# Engine lifecycle
# ═══════════════════════════════════════════════════════════════════════


async def create_engine() -> AsyncEngine:
    """Build and return a connection-pooled async engine.

    Pool settings
    -------------
    * ``pool_size=20`` — steady-state connections in the pool.
    * ``max_overflow=10`` — additional connections allowed under load.
    * ``pool_pre_ping=True`` — verify connection liveness before handing
      it out (mitigates stale NAT / firewall timeouts).
    * ``pool_recycle=3600`` — recycle connections after one hour to
      avoid long-running connection issues.
    """
    return create_async_engine(
        settings.DATABASE_URL,
        pool_size=20,
        max_overflow=10,
        pool_pre_ping=True,
        pool_recycle=3600,
        echo=settings.LOG_LEVEL.lower() == "debug",
        json_serializer=orjson.dumps,
        json_deserializer=orjson.loads,
    )


async def dispose_engine(engine: AsyncEngine | None) -> None:
    """Gracefully close all pool connections."""
    if engine is not None:
        await engine.dispose()


async def init_db(engine: AsyncEngine) -> None:
    """Create all tables and run the TimescaleDB hypertable DDL.

    The ``after_create`` event on :class:`SystemMetric.__table__` handles
    the hypertable conversion, compression, and compression policy.
    """
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


# ═══════════════════════════════════════════════════════════════════════
# Session management
# ═══════════════════════════════════════════════════════════════════════


async def setup_session_factory(engine: AsyncEngine) -> None:
    """Initialise the module-level session factory (call during startup)."""
    global _session_factory
    _session_factory = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """Return the initialised session factory.

    Raises
    ------
    RuntimeError
        If called before :func:`setup_session_factory`.
    """
    if _session_factory is None:
        raise RuntimeError("Session factory not initialised. Call setup_session_factory() first.")
    return _session_factory


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency that yields a session from the factory."""
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
        finally:
            await session.close()


# ═══════════════════════════════════════════════════════════════════════
# Lifespan context manager
# ═══════════════════════════════════════════════════════════════════════


@contextlib.asynccontextmanager
async def connection_manager() -> AsyncGenerator[AsyncEngine, None]:
    """Context manager that creates the engine, initialises DB, yields,
    then disposes the pool.

    Intended for use inside the FastAPI ``lifespan`` context::

        async with connection_manager() as engine:
            app.state.engine = engine
            yield
    """
    engine = await create_engine()
    await init_db(engine)
    await setup_session_factory(engine)
    global _engine
    _engine = engine
    try:
        yield engine
    finally:
        await dispose_engine(engine)
        _engine = None
        global _session_factory
        _session_factory = None