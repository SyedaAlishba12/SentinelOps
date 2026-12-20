from langgraph.graph import StateGraph, START, END

from supervisor.state import SupervisorState
from supervisor.approval_service import approval_service
from supervisor.nodes import (
    check_policy,
    route_after_policy,
    request_approval,
)


def create_and_store_approval(state: SupervisorState) -> dict:
    """
    Create an approval request and store it in the approval service.
    """
    result = request_approval(state)

    approval = result.get("approval")

    if approval is not None:
        approval_service.create(approval)

    return result


def build_supervisor_graph():
    """
    Build and compile the initial SentinelOps Supervisor workflow.
    """

    builder = StateGraph(SupervisorState)

    # Register workflow nodes.
    builder.add_node("policy_check", check_policy)
    builder.add_node(
        "request_approval",
        create_and_store_approval,
    )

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

    # End after storing the approval request.
    builder.add_edge("request_approval", END)

    return builder.compile()
