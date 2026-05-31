"""REST endpoint for AI-driven metric diagnostics.

Uses the LangGraph agent with Redis caching and request throttling.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from langchain_core.messages import HumanMessage

from app.agent.workflow import agent
from app.cache import build_cache_key, check_throttle, get_cached, set_cached
from app.schemas import AnalysisRequest, AnalysisResponse
from app.settings import settings

router = APIRouter(prefix="/api/v1", tags=["analysis"])


@router.post(
    "/analyze",
    response_model=AnalysisResponse,
    status_code=status.HTTP_200_OK,
)
async def analyze_metrics(
    payload: AnalysisRequest,
) -> AnalysisResponse:
    """Run the LangGraph diagnostics agent on a telemetry query.

    The agent classifies the intent, invokes MCP tools (moving average,
    outlier detection, trend analysis), interprets the results, and
    returns a structured diagnostic.

    Responses are **cached** per ``(metric, time-window, params)``.
    Duplicate requests within the ``CACHE_TTL_SECONDS`` window are
    rate-limited (HTTP 429).
    """
    now = datetime.now(timezone.utc)
    default_start = now - timedelta(hours=1)

    start_time = payload.start_time if payload.start_time else default_start
    end_time = payload.end_time if payload.end_time else now
    metric_name = payload.metric_name or ""

    cache_key = build_cache_key(
        metric_name=metric_name or "auto",
        start_time=start_time.isoformat(),
        end_time=end_time.isoformat(),
        window_size=payload.window_size,
    )

    # ── Cache check ──────────────────────────────────────────────────────
    cached: dict[str, Any] | None = await get_cached(cache_key)
    if cached is not None:
        return AnalysisResponse(
            diagnostics=cached.get("diagnostics", ""),
            results=cached.get("results", {}),
            cache_hit=True,
        )

    # ── Throttle check ────────────────────────────────────────────────────
    allowed = await check_throttle(cache_key)
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"Too many identical queries for this time window. "
                f"Limit: {settings.CACHE_MAX_REQUESTS} "
                f"per {settings.CACHE_TTL_SECONDS}s."
            ),
        )

    # ── Execute agent ─────────────────────────────────────────────────────
    initial_state: dict[str, Any] = {
        "messages": [HumanMessage(content=payload.query)],
        "query_intent": "",
        "metric_names": [metric_name] if metric_name else [],
        "time_window": (start_time, end_time),
        "window_size": payload.window_size,
        "threshold": None,
        "mcp_results": {},
        "diagnostics": None,
        "error": None,
    }

    try:
        result = await agent.ainvoke(initial_state)
    except Exception as exc:  # noqa: BLE001
        return AnalysisResponse(
            diagnostics="",
            results={},
            error=f"Agent execution failed: {exc}",
        )

    diagnostics: str | None = result.get("diagnostics")
    diagnostics_str = diagnostics if diagnostics else "No diagnostic produced."

    response = AnalysisResponse(
        diagnostics=diagnostics_str,
        results=result.get("mcp_results", {}),
    )

    # ── Cache the response ────────────────────────────────────────────────
    await set_cached(cache_key, response.model_dump(mode="json"))

    return response