"""Workflow nodes for the LangGraph agent.

Each node is a pure async function that receives the current
:class:`AgentState` and returns a dictionary of state updates.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from langchain_anthropic import ChatAnthropic
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.tools import tool
from langgraph.prebuilt import ToolNode

from app.agent.state import AgentState
from app.mcp.server import (
    calculate_moving_average,
    detect_outliers,
    get_metrics_list,
    trend_analysis,
)
from app.settings import settings

# ═══════════════════════════════════════════════════════════════════════
# LLM
# ═══════════════════════════════════════════════════════════════════════

_llm = ChatAnthropic(model=settings.AGENT_MODEL_NAME, temperature=0)


# ═══════════════════════════════════════════════════════════════════════
# Tool wrappers  (langchain-compatible)
# ═══════════════════════════════════════════════════════════════════════


@tool
async def _tool_moving_average(
    metric_name: str,
    window_size: str,
    start_time: str,
    end_time: str,
) -> dict[str, Any]:
    """Compute time-bucketed moving average for a metric."""
    result = await calculate_moving_average(
        metric_name=metric_name,
        window_size=window_size,
        start_time=start_time,
        end_time=end_time,
    )
    return result.model_dump(mode="json")


@tool
async def _tool_detect_outliers(
    metric_name: str,
    start_time: str,
    end_time: str,
    threshold: float = 3.0,
) -> dict[str, Any]:
    """Detect anomalous metric values via Z-score."""
    result = await detect_outliers(
        metric_name=metric_name,
        start_time=start_time,
        end_time=end_time,
        threshold=threshold,
    )
    return result.model_dump(mode="json")


@tool
async def _tool_trend_analysis(
    metric_name: str,
    start_time: str,
    end_time: str,
    granularity: str = "1 hour",
) -> dict[str, Any]:
    """Analyse metric trends via linear regression."""
    result = await trend_analysis(
        metric_name=metric_name,
        start_time=start_time,
        end_time=end_time,
        granularity=granularity,
    )
    return result.model_dump(mode="json")


@tool
async def _tool_list_metrics() -> list[str]:
    """List all available metric names."""
    return await get_metrics_list()


_agent_tools = [
    _tool_moving_average,
    _tool_detect_outliers,
    _tool_trend_analysis,
    _tool_list_metrics,
]
_tool_node = ToolNode(_agent_tools)


# ═══════════════════════════════════════════════════════════════════════
# System prompt
# ═══════════════════════════════════════════════════════════════════════

_SYSTEM_PROMPT = SystemMessage(
    content=(
        "You are a time-series diagnostics agent. Your job is to analyse system "
        "metrics and produce structured diagnostic reports.\n\n"
        "## Workflow\n"
        "1. **Understand** the user's query. Identify the metric name(s), time "
        "window, and analysis intent (moving average, outlier detection, trend "
        "analysis, or a combination).\n"
        "2. **Gather data** — call the relevant MCP tools to fetch metric data. "
        "Use ``get_metrics_list`` first if you are unsure what metrics exist.\n"
        "3. **Analyse** the returned data — interpret statistics, identify "
        "anomalies, describe trends.\n"
        "4. **Respond** with a concise, structured diagnostic that includes "
        "the key findings, supporting numbers, and any recommended actions.\n\n"
        "## Time-window defaults\n"
        "If the user does not specify a time window, default to the **last 1 "
        "hour** (``start_time`` = now - 1 hour, ``end_time`` = now).\n\n"
        "## Formatting\n"
        "Use plain markdown for your diagnostic response. Include summary "
        "statistics (mean, stddev, min, max), outlier counts, and trend "
        "direction with R-squared confidence."
    )
)


# ═══════════════════════════════════════════════════════════════════════
# Nodes
# ═══════════════════════════════════════════════════════════════════════


async def intake_node(state: AgentState) -> dict[str, Any]:
    """Append the user's latest message to conversation history.

    If this is a new conversation (no prior messages), the user query is
    expected to be the last HumanMessage in ``state["messages"]``.
    """
    # No-op: the message is already in state["messages"]
    return {}


async def classify_node(state: AgentState) -> dict[str, Any]:
    """Use the LLM with bound tools to classify the query and decide
    which MCP tools to invoke.

    The LLM's tool-call output is returned; the ToolNode will execute
    the selected tools in the next step.
    """
    now = datetime.now(timezone.utc)
    default_start = (now - timedelta(hours=1)).isoformat()
    default_end = now.isoformat()

    context_message = HumanMessage(
        content=(
            f"Current UTC time is {now.isoformat()}. "
            f"If no window is specified, use start={default_start!r} and "
            f"end={default_end!r}.\n\n"
            f"User query: {state['messages'][-1].content}"
        )
    )

    llm_with_tools = _llm.bind_tools(_agent_tools)
    response = await llm_with_tools.ainvoke(
        [_SYSTEM_PROMPT] + state["messages"][:-1] + [context_message]
    )

    updates: dict[str, Any] = {"messages": [response]}

    return updates


def classify_router(state: AgentState) -> str:
    """After classification, route to ``tools`` if the LLM called a tool,
    otherwise route directly to ``respond``."""
    last_message = state["messages"][-1]
    if isinstance(last_message, AIMessage) and last_message.tool_calls:
        return "tools"
    return "respond"


async def analyze_node(state: AgentState) -> dict[str, Any]:
    """Feed tool results back to the LLM for interpretation.

    The LLM receives the tool outputs and produces a structured
    diagnostic narrative.
    """
    system_prompt = SystemMessage(
        content=(
            "You are a senior SRE analysing the metric data below. "
            "Interpret the statistics, identify any anomalies or trends, "
            "and produce a concise diagnostic report. "
            "Use plain markdown. Include summary statistics, outlier details "
            "(if any), trend direction with confidence, and recommended actions.\n\n"
            "If there are multiple metrics, address each one. "
            "If the error field is set, explain what went wrong and suggest a fix."
        )
    )
    response = await _llm.ainvoke([system_prompt] + state["messages"])
    return {"messages": [response], "diagnostics": str(response.content)}


def analyze_router(state: AgentState) -> str:
    """After analysis, route to ``respond`` unless an error flag is set
    or the LLM requested more tools."""
    last_message = state["messages"][-1]
    if isinstance(last_message, AIMessage) and last_message.tool_calls:
        return "tools"
    return "respond"


async def respond_node(state: AgentState) -> dict[str, Any]:
    """Final formatting step — ensures the diagnostic is stored."""
    # The diagnostics are already stored by analyze_node
    return {}


# ═══════════════════════════════════════════════════════════════════════
# ToolNode export
# ═══════════════════════════════════════════════════════════════════════

def get_tool_node() -> ToolNode:
    """Return the ToolNode instance for use in the graph."""
    return _tool_node