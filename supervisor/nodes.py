from contracts.enums import ApprovalDecision, IncidentStatus
from contracts.policy import get_action_policy
from supervisor.state import SupervisorState
from datetime import datetime, timezone
from uuid import uuid4

from contracts.schemas import ApprovalRecord


def check_policy(state: SupervisorState) -> dict:
    """
    Check whether the proposed recovery action is allowed.
    The fixed Python policy is the authority.
    The LLM cannot override this decision.
    """
    proposal = state["proposal"]

    if proposal is None:
        return {
            "status": IncidentStatus.FAILED,
            "errors": state["errors"] + [
                "Policy check failed: no remediation proposal received."
            ],
        }

    # Ensure this proposal belongs to the current incident.
    if proposal.incident_id != state["alert"].incident_id:
        return {
            "status": IncidentStatus.FAILED,
            "errors": state["errors"] + [
                "Policy check failed: proposal incident ID does not "
                "match the alert incident ID."
            ],
        }

    # Check the fixed action-target policy.
    policy = get_action_policy(
        action=proposal.action,
        target=proposal.target,
    )

    if policy is None:
        return {
            "status": IncidentStatus.FAILED,
            "errors": state["errors"] + [
                f"Policy denied action: {proposal.action.value} "
                f"on {proposal.target.value}."
            ],
        }

    return {
        "status": (
            IncidentStatus.PENDING_APPROVAL
            if policy["approval_required"]
            else IncidentStatus.RECOVERING
        ),
        "errors": state["errors"],
    }
def route_after_policy(state: SupervisorState) -> str:
    """
    Decide the next workflow step after policy validation.
    """
    status = state["status"]

    if status == IncidentStatus.RECOVERING:
        return "execute"

    if status == IncidentStatus.PENDING_APPROVAL:
        return "request_approval"

    return "stop"

def request_approval(state: SupervisorState) -> dict:
    """
    Prepare a human approval request for a high-risk action.
    Persistent storage is handled by Member 4.
    """
    proposal = state["proposal"]

    if proposal is None:
        return {
            "status": IncidentStatus.FAILED,
            "errors": state["errors"] + [
                "Approval request failed: no remediation proposal received."
            ],
        }

    if proposal.incident_id != state["alert"].incident_id:
        return {
            "status": IncidentStatus.FAILED,
            "errors": state["errors"] + [
                "Approval request failed: incident ID mismatch."
            ],
        }

    policy = get_action_policy(
        action=proposal.action,
        target=proposal.target,
    )

    if policy is None or not policy["approval_required"]:
        return {
            "status": IncidentStatus.FAILED,
            "errors": state["errors"] + [
                "Approval request rejected: action is not configured "
                "to require approval."
            ],
        }

    approval = ApprovalRecord(
        approval_id=uuid4(),
        incident_id=proposal.incident_id,
        action=proposal.action,
        target=proposal.target,
        parameters=proposal.parameters,
        risk=policy["risk"],
        status=ApprovalDecision.PENDING,
        requested_at=datetime.now(timezone.utc),
    )

    return {
        "approval": approval,
        "status": IncidentStatus.PENDING_APPROVAL,
        "errors": state["errors"],
    }

def handle_approval_decision(state: SupervisorState) -> dict:
    """
    Handle the human decision for a recovery action.
    The Executor must independently verify authorization.
    """
    proposal = state["proposal"]
    approval = state["approval"]

    if proposal is None or approval is None:
        return {
            "status": IncidentStatus.FAILED,
            "errors": state["errors"] + [
                "Approval handling failed: proposal or approval record is missing."
            ],
        }

    # Verify that the approval belongs to this exact proposal.
    if (
        approval.incident_id != state["alert"].incident_id
        or proposal.incident_id != state["alert"].incident_id
        or approval.action != proposal.action
        or approval.target != proposal.target
        or approval.parameters != proposal.parameters
    ):
        return {
            "status": IncidentStatus.FAILED,
            "errors": state["errors"] + [
                "Approval validation failed: approval does not match "
                "the current incident and remediation proposal."
            ],
        }

    # Handle the human decision.
    if approval.status == ApprovalDecision.APPROVED:
        return {
            "status": IncidentStatus.RECOVERING,
            "errors": state["errors"],
        }

    if approval.status == ApprovalDecision.REJECTED:
        return {
            "status": IncidentStatus.ESCALATED,
            "errors": state["errors"] + [
                "Human approval was rejected. Recovery was not executed."
            ],
        }

    if approval.status == ApprovalDecision.TIMED_OUT:
        return {
            "status": IncidentStatus.ESCALATED,
            "errors": state["errors"] + [
                "Human approval timed out. Recovery was not executed."
            ],
        }

    if approval.status == ApprovalDecision.PENDING:
        return {
            "status": IncidentStatus.PENDING_APPROVAL,
            "errors": state["errors"],
        }

    return {
        "status": IncidentStatus.FAILED,
        "errors": state["errors"] + [
            "Approval handling failed: unknown approval decision."
        ],
    }



