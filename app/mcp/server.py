"""FastMCP server exposing TimescaleDB-backed statistical tools.

Every tool is fully typed and accepts / returns Pydantic v2 models.
Safe for LLM invocation via the Model Context Protocol.
"""

from __future__ import annotations

from datetime import datetime, timezone

from fastmcp import FastMCP
from sqlalchemy.ext.asyncio import AsyncSession

from app.mcp.queries import (
    detect_outliers as _detect_outliers,
    list_metric_names as _list_metric_names,
    trend_analysis as _trend_analysis,
    window_aggregation as _window_aggregation,
)
from app.schemas import (
    MovingAverageResult,
    OutlierResult,
    TrendAnalysisResult,
)
from app.settings import settings

# Module-level session injection — set during app lifespan
_session_factory: callable | None = None


def set_session_factory(factory: type[AsyncSession]) -> None:  # noqa: ANN201
    """Inject the async session factory into the MCP server module.

    Called during the FastAPI lifespan so tools can open sessions.
    """
    global _session_factory  # noqa: PLW0603
    _session_factory = factory


# ═══════════════════════════════════════════════════════════════════════
# FastMCP instance
# ═══════════════════════════════════════════════════════════════════════

mcp = FastMCP(
    "system-observer",
    version="1.0.0",
    host=settings.MCP_SERVER_HOST,
    port=settings.MCP_SERVER_PORT,
)


# ═══════════════════════════════════════════════════════════════════════
# Helper
# ═══════════════════════════════════════════════════════════════════════


async def _get_session() -> AsyncSession:
    """Open a new async session from the injected factory."""
    if _session_factory is None:
        msg = "MCP session factory not initialised. Call set_session_factory() during startup."
        raise RuntimeError(msg)
    return _session_factory()  # type: ignore[return-value]


# ═══════════════════════════════════════════════════════════════════════
# Tools
# ═══════════════════════════════════════════════════════════════════════


@mcp.tool()
async def calculate_moving_average(
    metric_name: str,
    window_size: str,
    start_time: str,
    end_time: str,
) -> MovingAverageResult:
    """Compute time-bucketed moving average and related statistics.

    Uses TimescaleDB's ``time_bucket`` to group metric values into
    fixed-width windows and returns avg, stddev, median, min, max per
    bucket.

    Args:
        metric_name: The metric to aggregate (e.g. ``cpu_usage``).
        window_size: Bucket width as a TimescaleDB interval
            (e.g. ``'5 minutes'``, ``'1 hour'``).
        start_time: ISO-8601 start of the query window.
        end_time: ISO-8601 end of the query window.

    Returns:
        MovingAverageResult containing per-bucket statistics.
    """
    session = await _get_session()
    async with session:
        return await _window_aggregation(
            session,
            metric_name=metric_name,
            window_size=window_size,
            start_time=_parse_dt(start_time),
            end_time=_parse_dt(end_time),
        )


@mcp.tool()
async def detect_outliers(
    metric_name: str,
    start_time: str,
    end_time: str,
    threshold: float = 3.0,
) -> OutlierResult:
    """Detect anomalous metric values using Z-score outlier detection.

    Computes the population mean and standard deviation over the window,
    then returns every point whose absolute Z-score exceeds the threshold.

    Args:
        metric_name: The metric to analyse (e.g. ``cpu_usage``).
        start_time: ISO-8601 start of the query window.
        end_time: ISO-8601 end of the query window.
        threshold: Z-score threshold (default 3.0).  Higher values are
            more conservative (fewer outliers).

    Returns:
        OutlierResult with the list of outlier points and metadata.
    """
    session = await _get_session()
    async with session:
        return await _detect_outliers(
            session,
            metric_name=metric_name,
            start_time=_parse_dt(start_time),
            end_time=_parse_dt(end_time),
            threshold=threshold,
        )


@mcp.tool()
async def trend_analysis(
    metric_name: str,
    start_time: str,
    end_time: str,
    granularity: str = "1 hour",
) -> TrendAnalysisResult:
    """Analyse metric trends via linear regression over time-buckets.

    Uses PostgreSQL ``regr_slope`` / ``regr_intercept`` / ``regr_r2``
    aggregate functions over epoch-pairs for each time bucket.

    Args:
        metric_name: The metric to analyse (e.g. ``cpu_usage``).
        start_time: ISO-8601 start of the query window.
        end_time: ISO-8601 end of the query window.
        granularity: Time-bucket width (e.g. ``'1 hour'``, ``'30 minutes'``).

    Returns:
        TrendAnalysisResult with bucket values, regression coefficients,
        and a trend direction classification.
    """
    session = await _get_session()
    async with session:
        return await _trend_analysis(
            session,
            metric_name=metric_name,
            start_time=_parse_dt(start_time),
            end_time=_parse_dt(end_time),
            granularity=granularity,
        )


@mcp.tool()
async def get_metrics_list() -> list[str]:
    """Return all distinct metric names stored in the hypertable.

    Useful for discovering what metrics are available before running
    deeper analysis.

    Returns:
        Alphabetically sorted list of metric name strings.
    """
    session = await _get_session()
    async with session:
        return await _list_metric_names(session)


# ═══════════════════════════════════════════════════════════════════════
# Internal helpers
# ═══════════════════════════════════════════════════════════════════════


def _parse_dt(iso_str: str) -> datetime:
    """Parse an ISO-8601 string to a timezone-aware datetime."""
    dt = datetime.fromisoformat(iso_str)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt