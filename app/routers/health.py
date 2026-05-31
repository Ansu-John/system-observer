"""Health-check endpoints for Kubernetes probes and operational monitoring."""

from __future__ import annotations

from fastapi import APIRouter, Response, status
from sqlalchemy import text as sa_text

from app.cache import ping_redis
from app.database import get_session_factory
from app.schemas import HealthStatus

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthStatus, status_code=status.HTTP_200_OK)
async def health_check() -> HealthStatus:
    """Lightweight liveness probe — checks only that the app is running."""
    return HealthStatus()


@router.get("/readiness")
async def readiness_check() -> Response:
    """Readiness probe — verifies database and Redis connectivity.

    Returns HTTP 503 if any upstream dependency is unreachable.
    """
    status_data = HealthStatus()

    # Database
    try:
        factory = get_session_factory()
        async with factory() as session:
            await session.execute(sa_text("SELECT 1"))
        status_data.database = "connected"
    except Exception:  # noqa: BLE001
        status_data.database = "disconnected"
        status_data.status = "degraded"

    # Redis
    if await ping_redis():
        status_data.redis = "connected"
    else:
        status_data.redis = "disconnected"
        status_data.status = "degraded"

    http_status = status.HTTP_200_OK if status_data.status == "ok" else status.HTTP_503_SERVICE_UNAVAILABLE
    return Response(
        content=status_data.model_dump_json(),
        media_type="application/json",
        status_code=http_status,
    )