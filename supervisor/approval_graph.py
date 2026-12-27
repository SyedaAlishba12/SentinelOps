"""Persistent LangGraph approval gate."""

import sqlite3
from contextlib import contextmanager
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import StateGraph, START, END
from langgraph.types import interrupt, Command

from contracts.enums import IncidentStatus
from sentinel_database import save_approval
from supervisor.state import SupervisorState
from supervisor.nodes import (
    check_policy,
    route_after_policy,
    request_approval,
)
from supervisor.continuation import continue_after_approval


def store_approval(state: SupervisorState) -> dict:
    result = request_approval(state)

    approval = result.get("approval")
    proposal = state.get("proposal")

    if approval is None:
        return result

    approval_data = approval.model_dump(mode="json")

    if proposal is not None:
        approval_data.update({
            "reason": proposal.reason,
            "expected_side_effects": proposal.expected_side_effects,
        })

    saved = save_approval(approval_data)

    if not isinstance(saved, dict) or not saved.get("ok"):
        return {
            "approval": None,
            "status": IncidentStatus.FAILED,
            "errors": state["errors"] + [
                "Could not persist approval request."
            ],
        }

    return result


def wait_for_approval(state: SupervisorState) -> dict:
    approval = state["approval"]

    if approval is None:
        return {
            "status": IncidentStatus.FAILED,
            "errors": state["errors"] + [
                "Approval record is missing."
            ],
        }

    # LangGraph pauses here. The database remains authoritative.
    interrupt({
        "approval_id": str(approval.approval_id),
        "incident_id": str(approval.incident_id),
    })

    updated = continue_after_approval(dict(state))

    return {
        "approval": updated["approval"],
        "status": updated["status"],
        "errors": updated["errors"],
    }


@contextmanager
def open_approval_graph(
    checkpoint_path: str = "data/supervisor_checkpoints.sqlite",
):
    path = Path(checkpoint_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    connection = sqlite3.connect(
        str(path),
        check_same_thread=False,
    )

    try:
        saver = SqliteSaver(connection)

        builder = StateGraph(SupervisorState)

        builder.add_node("policy_check", check_policy)
        builder.add_node("store_approval", store_approval)
        builder.add_node("wait_for_approval", wait_for_approval)

        builder.add_edge(START, "policy_check")

        builder.add_conditional_edges(
            "policy_check",
            route_after_policy,
            {
                "execute": END,
                "request_approval": "store_approval",
                "stop": END,
            },
        )

        builder.add_conditional_edges(
            "store_approval",
            lambda state: (
                "wait"
                if state["status"] == IncidentStatus.PENDING_APPROVAL
                else "stop"
            ),
            {
                "wait": "wait_for_approval",
                "stop": END,
            },
        )

        builder.add_edge("wait_for_approval", END)

        yield builder.compile(checkpointer=saver)

    finally:
        connection.close()


def start_approval_graph(state: SupervisorState) -> dict:
    config = {
        "configurable": {
            "thread_id": str(state["alert"].incident_id),
        }
    }

    with open_approval_graph() as graph:
        return graph.invoke(state, config=config)


def resume_approval_graph(incident_id: str) -> dict:
    config = {
        "configurable": {
            "thread_id": str(incident_id),
        }
    }

    with open_approval_graph() as graph:
        return graph.invoke(
            Command(resume=True),
            config=config,
        )
