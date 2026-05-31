"""LangGraph agent state definition."""

from __future__ import annotations

from datetime import datetime
from typing import Any, TypedDict

from langgraph.graph import Messages


class AgentState(TypedDict):
    """State carried through the LangGraph agent workflow.

    Attributes
    ----------
    messages : list[AnyMessage]
        Full conversation history (LangGraph message objects).
    query_intent : str
        Classified intent from the user's natural-language query
        (e.g. ``"moving_average"``, ``"outlier_detection"``,
        ``"trend_analysis"``, ``"unknown"``).
    metric_names : list[str]
        Metric name(s) identified from the query.
    time_window : tuple[datetime, datetime] | None
        Start and end of the analysis window inferred from the query.
        ``None`` means the agent should default to the last hour.
    window_size : str | None
        Time-bucket granularity (e.g. ``"5 minutes"``).
        ``None`` means the agent should pick a sensible default.
    threshold : float | None
        Outlier Z-score threshold (only relevant for outlier detection).
    mcp_results : dict[str, Any]
        Raw results returned by the MCP ToolNode, keyed by tool name.
    diagnostics : str | None
        Final structured diagnostic narrative produced by the LLM.
    error : str | None
        Error message if any step in the graph failed.
    """

    messages: Messages
    query_intent: str
    metric_names: list[str]
    time_window: tuple[datetime, datetime] | None
    window_size: str | None
    threshold: float | None
    mcp_results: dict[str, Any]
    diagnostics: str | None
    error: str | None