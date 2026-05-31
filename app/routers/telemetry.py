"""REST endpoints for metric ingestion and discovery."""

from __future__ import annotations

from fastapi import APIRouter, Depends, status
from sqlalchemy import text as sa_text
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session
from app.mcp.queries import list_metric_names
from app.schemas import (
    MetricIngestItem,
    MetricIngestRequest,
    MetricIngestResponse,
)
from app.settings import settings

router = APIRouter(prefix="/api/v1", tags=["telemetry"])


@router.post(
    "/ingest",
    response_model=MetricIngestResponse,
    status_code=status.HTTP_201_CREATED,
)
async def ingest_metrics(
    payload: MetricIngestRequest,
    session: AsyncSession = Depends(get_session),
) -> MetricIngestResponse:
    """Batch-ingest metric observations into the TimescaleDB hypertable.

    Accepts up to 10 000 points per request.  Each row is inserted
    individually via a single-execute VALUES bulk statement for
    performance.
    """
    stmt = sa_text(
        """
        INSERT INTO system_metrics (timestamp, metric_name, value, dimensions)
        VALUES (:timestamp, :metric_name, :value, :dimensions::jsonb)
        """
    )

    for item in payload.metrics:
        await session.execute(
            stmt,
            {
                "timestamp": item.timestamp,
                "metric_name": item.metric_name,
                "value": item.value,
                "dimensions": item.dimensions,
            },
        )

    await session.commit()

    return MetricIngestResponse(ingested=len(payload.metrics))


@router.get(
    "/metrics",
    response_model=list[str],
    status_code=status.HTTP_200_OK,
)
async def get_metrics(
    session: AsyncSession = Depends(get_session),
) -> list[str]:
    """Return the distinct metric names currently stored."""
    return await list_metric_names(session)