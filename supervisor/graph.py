
from langgraph.graph import StateGraph, START, END

from supervisor.state import SupervisorState
from supervisor.nodes import (
    check_policy,
    route_after_policy,
    request_approval,
)


def build_supervisor_graph():
    """
    Build and compile the initial SentinelOps Supervisor workflow.
    """

    builder = StateGraph(SupervisorState)

    # Register workflow nodes.
    builder.add_node("policy_check", check_policy)
    builder.add_node("request_approval", request_approval)

    # Starting point.
    builder.add_edge(START, "policy_check")

    # Choose the next path after policy validation.
    builder.add_conditional_edges(
        "policy_check",
        route_after_policy,
        {
            "execute": END,
            "request_approval": "request_approval",
            "stop": END,
        },
    )

    # End after preparing the approval request.
    builder.add_edge("request_approval", END)

    return builder.compile()
