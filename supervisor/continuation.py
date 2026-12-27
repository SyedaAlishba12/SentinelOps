from sentinel_database import get_approval

from contracts.enums import IncidentStatus
from supervisor.nodes import handle_approval_decision
from supervisor.state import SupervisorState


def continue_after_approval(
    state: SupervisorState,
) -> SupervisorState:
    """Continue using the authoritative database approval."""

    approval = state["approval"]

    if approval is None:
        state["status"] = IncidentStatus.FAILED
        state["errors"] = state["errors"] + [
            "Continuation failed: approval record is missing."
        ]
        return state

    updated_approval = get_approval(str(approval.approval_id))

    if updated_approval is None:
        state["status"] = IncidentStatus.FAILED
        state["errors"] = state["errors"] + [
            "Continuation failed: approval not found in database."
        ]
        return state

    state["approval"] = updated_approval
    state.update(handle_approval_decision(state))

    return state
