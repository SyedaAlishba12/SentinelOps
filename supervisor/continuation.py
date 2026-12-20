from supervisor.approval_service import approval_service
from supervisor.nodes import handle_approval_decision
from supervisor.state import SupervisorState

from contracts.enums import IncidentStatus


def continue_after_approval(
    state: SupervisorState,
) -> SupervisorState:
    """
    Retrieve the latest approval and continue the workflow.
    """

    approval = state["approval"]

    if approval is None:
        state["status"] = IncidentStatus.FAILED
        state["errors"] = state["errors"] + [
            "Continuation failed: approval record is missing."
        ]
        return state

    try:
        updated_approval = approval_service.get(
            approval.approval_id
        )

    except ValueError as exc:
        state["status"] = IncidentStatus.FAILED
        state["errors"] = state["errors"] + [
            f"Continuation failed: {exc}"
        ]
        return state

    state["approval"] = updated_approval

    result = handle_approval_decision(state)

    state.update(result)

    return state