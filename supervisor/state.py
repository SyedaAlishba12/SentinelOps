
from typing import TypedDict

from contracts.enums import IncidentStatus
from contracts.schemas import (
    Alert,
    ApprovalRecord,
    Diagnosis,
    ExecutorResult,
    RecoveryVerification,
    RemediationProposal,
)


class SupervisorState(TypedDict):
    """
    Shared state maintained throughout one SentinelOps incident workflow.
    """

    # Original incident information
    alert: Alert

    # Information produced by other agents
    diagnosis: Diagnosis | None
    proposal: RemediationProposal | None

    # Approval and execution information
    approval: ApprovalRecord | None
    executor_result: ExecutorResult | None
    verification: RecoveryVerification | None

    # Workflow tracking
    status: IncidentStatus
    retry_count: int
    investigation_attempts: int

    # Error tracking
    errors: list[str]


def create_initial_state(alert: Alert) -> SupervisorState:
    """
    Create a fresh workflow state for a new incident.
    """

    return {
        "alert": alert,
        "diagnosis": None,
        "proposal": None,
        "approval": None,
        "executor_result": None,
        "verification": None,
        "status": IncidentStatus.DETECTED,
        "retry_count": 0,
        "investigation_attempts": 0,
        "errors": [],
    }
