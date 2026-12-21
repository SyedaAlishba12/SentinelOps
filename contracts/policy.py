from contracts.enums import (
    DiagnosticTool,
    RecoveryAction,
    ServiceName,
)


# Single authoritative recovery policy.
# Any action-target combination not listed here is denied.

ACTION_POLICY = {
    (RecoveryAction.RESTART_CONTAINER, ServiceName.BANKING_API): {
        "risk": "low",
        "approval_required": False,
    },
    (RecoveryAction.RESTART_CONTAINER, ServiceName.PAYMENT_WORKER): {
        "risk": "low",
        "approval_required": False,
    },
    (RecoveryAction.RESTART_CONTAINER, ServiceName.REDIS): {
        "risk": "low",
        "approval_required": False,
    },
    (RecoveryAction.RESTART_CONTAINER, ServiceName.POSTGRES): {
        "risk": "high",
        "approval_required": True,
    },
    (RecoveryAction.ROLLBACK_DEPLOYMENT, ServiceName.BANKING_API): {
        "risk": "high",
        "approval_required": True,
    },
    (RecoveryAction.ROLLBACK_DEPLOYMENT, ServiceName.PAYMENT_WORKER): {
        "risk": "high",
        "approval_required": True,
    },
    (RecoveryAction.UPDATE_APPROVED_CONFIG, ServiceName.BANKING_API): {
        "risk": "high",
        "approval_required": True,
    },
}


def get_action_policy(
    action: RecoveryAction,
    target: ServiceName,
) -> dict | None:
    """Return the fixed policy for an action and target."""
    return ACTION_POLICY.get((action, target))


def is_action_allowed(
    action: RecoveryAction,
    target: ServiceName,
) -> bool:
    """Check whether an action is explicitly allowed."""
    return get_action_policy(action, target) is not None


# Read-only diagnostic tools available to the Diagnoser.
# Generated from the shared DiagnosticTool enum.

DIAGNOSTIC_TOOLS = {
    tool.value for tool in DiagnosticTool
}