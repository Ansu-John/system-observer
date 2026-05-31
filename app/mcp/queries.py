"""Raw async SQL query builders for TimescaleDB aggregations.

Every function takes an :class:`AsyncSession` and returns typed Pydantic
models.  No mock / placeholder code — all queries execute against the real
``system_metrics`` hypertable.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas import (
    MovingAverageResult,
    OutlierPoint,
    OutlierResult,
    TrendAnalysisResult,
    WindowBucket,
)


# ═══════════════════════════════════════════════════════════════════════
# Windowed aggregation  (moving average)
# ═══════════════════════════════════════════════════════════════════════


async def window_aggregation(
    session: AsyncSession,
    *,
    metric_name: str,
    window_size: str,
    start_time: datetime,
    end_time: datetime,
) -> MovingAverageResult:
    """Compute windowed statistics via ``time_bucket``.

    Parameters
    ----------
    session
        An active async DB session.
    metric_name
        Name of the metric to aggregate.
    window_size
        TimescaleDB time-bucket interval (e.g. ``'5 minutes'``, ``'1 hour'``).
    start_time, end_time
        Inclusive query window.

    Returns
    -------
    MovingAverageResult
        List of per-bucket statistics including avg, stddev, median, min, max.
    """
    stmt = text(
        """
        SELECT
            time_bucket(:window_size, timestamp) AS bucket,
            metric_name,
            AVG(value)::DOUBLE PRECISION AS avg_val,
            STDDEV(value)::DOUBLE PRECISION AS stddev_val,
            COUNT(*)::BIGINT AS sample_count,
            COALESCE(
                PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY value),
                0
            )::DOUBLE PRECISION AS median_val,
            MIN(value)::DOUBLE PRECISION AS min_val,
            MAX(value)::DOUBLE PRECISION AS max_val
        FROM system_metrics
        WHERE metric_name = :metric_name
          AND timestamp BETWEEN :start_time AND :end_time
        GROUP BY bucket, metric_name
        ORDER BY bucket
        """
    )
    result = await session.execute(
        stmt,
        {
            "window_size": window_size,
            "metric_name": metric_name,
            "start_time": start_time,
            "end_time": end_time,
        },
    )
    rows: Sequence[tuple[datetime, str, float, float | None, int, float, float, float]] = (
        result.fetchall()
    )

    buckets = [
        WindowBucket(
            bucket=row[0],
            metric_name=row[1],
            avg_val=row[2],
            stddev_val=row[3] if row[3] is not None else None,
            sample_count=row[4],
            median_val=row[5],
            min_val=row[6],
            max_val=row[7],
        )
        for row in rows
    ]

    return MovingAverageResult(buckets=buckets)


# ═══════════════════════════════════════════════════════════════════════
# Outlier detection  (Z-score method)
# ═══════════════════════════════════════════════════════════════════════


async def detect_outliers(
    session: AsyncSession,
    *,
    metric_name: str,
    start_time: datetime,
    end_time: datetime,
    threshold: float = 3.0,
) -> OutlierResult:
    """Detect anomalous values using a Z-score threshold.

    The query first computes the population mean and standard deviation
    over the requested window, then returns every point whose absolute
    Z-score exceeds ``threshold``.

    If the population stddev is zero (all values identical) the query
    returns an empty result because no point can be an outlier by this
    definition.
    """
    stmt = text(
        """
        WITH stats AS (
            SELECT
                AVG(value)::DOUBLE PRECISION AS mean,
                STDDEV(value)::DOUBLE PRECISION AS stddev
            FROM system_metrics
            WHERE metric_name = :metric_name
              AND timestamp BETWEEN :start_time AND :end_time
        )
        SELECT
            sm.timestamp,
            sm.value::DOUBLE PRECISION,
            sm.dimensions,
            CASE
                WHEN stats.stddev > 0
                THEN ABS(sm.value - stats.mean) / stats.stddev
                ELSE 0
            END::DOUBLE PRECISION AS z_score
        FROM system_metrics sm, stats
        WHERE sm.metric_name = :metric_name
          AND sm.timestamp BETWEEN :start_time AND :end_time
          AND (
              stats.stddev > 0
              AND ABS(sm.value - stats.mean) > :threshold * stats.stddev
          )
        ORDER BY sm.timestamp
        """
    )
    result = await session.execute(
        stmt,
        {
            "metric_name": metric_name,
            "start_time": start_time,
            "end_time": end_time,
            "threshold": threshold,
        },
    )
    rows: Sequence[tuple[datetime, float, dict, float]] = result.fetchall()

    outliers = [
        OutlierPoint(timestamp=row[0], value=row[1], dimensions=row[2], z_score=round(row[3], 4))
        for row in rows
    ]

    return OutlierResult(outliers=outliers, threshold=threshold, total_outliers=len(outliers))


# ═══════════════════════════════════════════════════════════════════════
# Trend analysis  (linear regression via TimescaleDB)
# ═══════════════════════════════════════════════════════════════════════


async def trend_analysis(
    session: AsyncSession,
    *,
    metric_name: str,
    start_time: datetime,
    end_time: datetime,
    granularity: str = "1 hour",
) -> TrendAnalysisResult:
    """Run a linear regression over time-bucketed values.

    Uses PostgreSQL's built-in aggregate functions ``regr_slope``,
    ``regr_intercept``, and ``regr_r2`` on epoch-epoch pairs.

    The ``direction`` field is set to **up** if the slope is >0.01
    (per-second scaled to per-granularity), **down** if < -0.01, and
    **stable** otherwise.
    """
    stmt = text(
        """
        WITH buckets AS (
            SELECT
                time_bucket(:granularity, timestamp) AS bucket,
                AVG(value)::DOUBLE PRECISION AS avg_val
            FROM system_metrics
            WHERE metric_name = :metric_name
              AND timestamp BETWEEN :start_time AND :end_time
            GROUP BY bucket
            ORDER BY bucket
        ),
        regression AS (
            SELECT
                COALESCE(regr_slope(avg_val, bucket_epoch), 0)::DOUBLE PRECISION AS slope,
                COALESCE(regr_intercept(avg_val, bucket_epoch), 0)::DOUBLE PRECISION AS intercept,
                COALESCE(regr_r2(avg_val, bucket_epoch), 0)::DOUBLE PRECISION AS r_squared
            FROM (
                SELECT avg_val, EXTRACT(EPOCH FROM bucket) AS bucket_epoch
                FROM buckets
            ) sub
        )
        SELECT
            b.bucket,
            b.avg_val,
            r.slope,
            r.intercept,
            r.r_squared
        FROM buckets b, regression r
        ORDER BY b.bucket
        """
    )
    result = await session.execute(
        stmt,
        {
            "granularity": granularity,
            "metric_name": metric_name,
            "start_time": start_time,
            "end_time": end_time,
        },
    )
    rows: Sequence[tuple[datetime, float, float, float, float]] = result.fetchall()

    if not rows:
        # No data → return a zero-trend result
        return TrendAnalysisResult(
            buckets=[],
            slope=0.0,
            intercept=0.0,
            r_squared=0.0,
            direction="stable",
            description="No data available for the requested time window.",
        )

    slope = float(rows[0][2])
    intercept = float(rows[0][3])
    r_squared = float(rows[0][4])

    # Classify direction using a normalised threshold
    # granularity in seconds
    try:
        bucket_seconds = _parse_interval_seconds(granularity)
    except ValueError:
        bucket_seconds = 3600  # default to 1 hour

    normalised_slope = slope * float(bucket_seconds)

    if normalised_slope > 0.01:
        direction = "up"
    elif normalised_slope < -0.01:
        direction = "down"
    else:
        direction = "stable"

    buckets = [TrendBucket(bucket=row[0], avg_val=row[1]) for row in rows]

    # Build human-readable description
    desc_parts: list[str] = [
        f"Trend direction: {direction}",
        f"Linear slope: {slope:.6f} per second ({normalised_slope:.4f} per {granularity})",
        f"R-squared: {r_squared:.4f}",
    ]
    if direction == "up":
        desc_parts.append("Values are increasing over the window.")
    elif direction == "down":
        desc_parts.append("Values are decreasing over the window.")
    else:
        desc_parts.append("Values are relatively flat with no significant trend.")

    return TrendAnalysisResult(
        buckets=buckets,
        slope=round(slope, 6),
        intercept=round(intercept, 6),
        r_squared=round(r_squared, 4),
        direction=direction,
        description=" ".join(desc_parts),
    )


# ═══════════════════════════════════════════════════════════════════════
# Utilities
# ═══════════════════════════════════════════════════════════════════════


def _parse_interval_seconds(interval: str) -> int:
    """Roughly parse a TimescaleDB interval string into seconds.

    Supports: ``'N minutes'``, ``'N hour'``, ``'N hours'``, ``'N day'``,
    ``'N days'``.  Raises ``ValueError`` for unrecognised formats.
    """
    interval = interval.strip().lower()
    parts = interval.split()
    if len(parts) != 2:
        raise ValueError(f"Cannot parse interval: {interval!r}")

    try:
        value = int(parts[0])
    except ValueError:
        raise ValueError(f"Non-numeric interval value: {parts[0]!r}") from None

    unit = parts[1].rstrip("s")  # plural → singular

    if unit in ("second", "seconds"):
        return value
    if unit in ("minute", "minutes"):
        return value * 60
    if unit in ("hour", "hours"):
        return value * 3600
    if unit in ("day", "days"):
        return value * 86400

    raise ValueError(f"Unknown interval unit: {unit!r}")


async def list_metric_names(session: AsyncSession) -> list[str]:
    """Return the distinct metric names stored in the hypertable."""
    stmt = text("SELECT DISTINCT metric_name FROM system_metrics ORDER BY metric_name")
    result = await session.execute(stmt)
    return [row[0] for row in result.fetchall()]