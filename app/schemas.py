"""Pydantic v2 request / response schemas for the API and MCP layer."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


# ═══════════════════════════════════════════════════════════════════════
# Metric ingest
# ═══════════════════════════════════════════════════════════════════════


class MetricIngestItem(BaseModel):
    """A single metric observation to be written into the hypertable."""

    timestamp: datetime = Field(..., description="ISO-8601 observation timestamp")
    metric_name: str = Field(..., max_length=255, description="Metric identifier")
    value: float = Field(..., description="Numeric value")
    dimensions: dict[str, Any] = Field(default_factory=dict, description="JSONB metadata")


class MetricIngestRequest(BaseModel):
    """Batch ingest payload."""

    metrics: list[MetricIngestItem] = Field(..., min_length=1, max_length=10_000)


class MetricIngestResponse(BaseModel):
    """Confirmation after successful ingest."""

    ingested: int = Field(..., description="Number of rows written")
    status: str = "ok"


# ═══════════════════════════════════════════════════════════════════════
# MCP / analysis results
# ═══════════════════════════════════════════════════════════════════════


class WindowBucket(BaseModel):
    """One time-bucket in a windowed aggregation result."""

    bucket: datetime
    metric_name: str
    avg_val: float
    stddev_val: float | None
    sample_count: int
    median_val: float
    min_val: float
    max_val: float


class MovingAverageResult(BaseModel):
    """Result of a moving-average / windowed aggregation query."""

    buckets: list[WindowBucket]


class OutlierPoint(BaseModel):
    """A single outlier observation."""

    timestamp: datetime
    value: float
    dimensions: dict[str, Any]
    z_score: float | None = None


class OutlierResult(BaseModel):
    """Result of an outlier detection query."""

    outliers: list[OutlierPoint]
    threshold: float
    total_outliers: int


class TrendBucket(BaseModel):
    """One bucket in a trend analysis."""

    bucket: datetime
    avg_val: float


class TrendAnalysisResult(BaseModel):
    """Result of a trend analysis (linear regression over time-buckets)."""

    buckets: list[TrendBucket]
    slope: float
    intercept: float
    r_squared: float
    direction: str = Field(..., description="One of: up, down, stable")
    description: str


# ═══════════════════════════════════════════════════════════════════════
# Agent / diagnostic
# ═══════════════════════════════════════════════════════════════════════


class AnalysisRequest(BaseModel):
    """Request payload for the AI-driven analysis endpoint."""

    query: str = Field(..., min_length=1, description="Natural-language diagnostic query")
    metric_name: str | None = Field(None, description="Override: specific metric name")
    start_time: datetime | None = Field(None, description="Override: window start")
    end_time: datetime | None = Field(None, description="Override: window end")
    window_size: str | None = Field(None, description="Override: aggregation window (e.g. '5 minutes')")


class AnalysisResponse(BaseModel):
    """Response from the LangGraph agent after processing an analysis."""

    diagnostics: str = Field(..., description="Structured diagnostic narrative")
    results: dict[str, Any] = Field(default_factory=dict, description="Raw tool results")
    cache_hit: bool = Field(False, description="Whether the response was served from cache")
    error: str | None = Field(None, description="Error message if the analysis failed")


# ═══════════════════════════════════════════════════════════════════════
# Health
# ═══════════════════════════════════════════════════════════════════════


class HealthStatus(BaseModel):
    """Health-check response."""

    status: str = "ok"
    database: str = "connected"
    redis: str = "connected"
    version: str = "1.0.0"