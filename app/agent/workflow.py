"""LangGraph graph definition for the diagnostics agent.

Builds a ``StateGraph`` with the following topology::

    [INTAKE] → [CLASSIFY] → [TOOLS] → [ANALYZE] → [RESPOND] → END
                   │                      │
                   └── (no tool call) ────┘
                   ┌── (retry) ←───────────┘
"""

from __future__ import annotations

from langgraph.graph import END, StateGraph

from app.agent.nodes import (
    analyze_node,
    analyze_router,
    classify_node,
    classify_router,
    get_tool_node,
    intake_node,
    respond_node,
)
from app.agent.state import AgentState


def build_agent() -> StateGraph:
    """Construct and compile the diagnostics agent graph.

    Returns
    -------
    StateGraph
        A compiled ``StateGraph`` whose ``.ainvoke()`` method accepts
        an :class:`AgentState` dict.
    """
    workflow = StateGraph(AgentState)

    # Register nodes
    workflow.add_node("intake", intake_node)
    workflow.add_node("classify", classify_node)
    workflow.add_node("tools", get_tool_node())
    workflow.add_node("analyze", analyze_node)
    workflow.add_node("respond", respond_node)

    # Entry point
    workflow.set_entry_point("intake")

    # Edges
    workflow.add_edge("intake", "classify")

    # After classification, either call tools or respond directly
    workflow.add_conditional_edges(
        "classify",
        classify_router,
        {"tools": "tools", "respond": "respond"},
    )

    # After tools execute, analyse the results
    workflow.add_edge("tools", "analyze")

    # After analysis, either retry tools or respond
    workflow.add_conditional_edges(
        "analyze",
        analyze_router,
        {"tools": "tools", "respond": "respond"},
    )

    # Terminal
    workflow.add_edge("respond", END)

    return workflow.compile()


# Compiled singleton
agent = build_agent()