"""
Rule-based baseline: a traditional recovery system with no AI.

It only chooses a predefined recovery action from what the Monitor can see
(alert symptom, service and the recent_deployment flag). It never diagnoses a
root cause, creates approvals or runs actions. The Supervisor still applies the
fixed policy, the approval gate, the Executor and the health checks.

This rule table is frozen in Week 6 and is never edited after results are seen.
"""
from dataclasses import dataclass

from contracts.enums import AlertType, RecoveryAction, ServiceName
from contracts.policy import get_action_policy
from contracts.schemas import Alert, RemediationProposal


@dataclass(frozen=True)
class Rule:
    alert_type: AlertType
    services: tuple[ServiceName, ...]
    action: RecoveryAction
    requires_recent_deployment: bool = False


ALL_SERVICES = tuple(ServiceName)

RULE_TABLE: tuple[Rule, ...] = (
    Rule(AlertType.SERVICE_DOWN, ALL_SERVICES, RecoveryAction.RESTART_CONTAINER),
    Rule(AlertType.HIGH_CPU, ALL_SERVICES, RecoveryAction.RESTART_CONTAINER),
    Rule(AlertType.HIGH_MEMORY, ALL_SERVICES, RecoveryAction.RESTART_CONTAINER),
    Rule(
        AlertType.ERROR_RATE_HIGH,
        (ServiceName.BANKING_API,),
        RecoveryAction.ROLLBACK_DEPLOYMENT,
        requires_recent_deployment=True,
    ),
    Rule(
        AlertType.HEALTH_CHECK_FAILING,
        (ServiceName.BANKING_API,),
        RecoveryAction.ROLLBACK_DEPLOYMENT,
        requires_recent_deployment=True,
    ),
)
# HIGH_LATENCY and any other symptom match no rule: no automated recovery, escalate.

SIDE_EFFECTS: dict[RecoveryAction, list[str]] = {
    RecoveryAction.RESTART_CONTAINER: [
        "The service is briefly unavailable while it restarts",
    ],
    RecoveryAction.ROLLBACK_DEPLOYMENT: [
        "The service returns to the previous image version",
        "The service is briefly unavailable while it restarts",
    ],
}


def find_rule(alert: Alert) -> Rule | None:
    """The rule that matches this alert, or None if there is no rule."""
    for rule in RULE_TABLE:
        if alert.alert_type == rule.alert_type and alert.service in rule.services:
            if rule.requires_recent_deployment and alert.recent_deployment is not True:
                return None
            return rule
    return None


def explain_decision(alert: Alert) -> str:
    """A plain sentence saying what the baseline decided and why."""
    rule = find_rule(alert)
    if rule is None:
        return (
            f"No baseline rule for {alert.alert_type.value} on {alert.service.value}: "
            "no automated recovery, escalate"
        )
    condition = " with a recent deployment" if rule.requires_recent_deployment else ""
    return (
        f"Baseline rule: {alert.alert_type.value} on {alert.service.value}{condition} "
        f"-> {rule.action.value}({alert.service.value})"
    )


def propose_remediation(alert: Alert) -> RemediationProposal | None:
    """
    Choose a recovery action for an alert, or return None when no rule matches.

    None means: record that no automated recovery exists and escalate.
    """
    rule = find_rule(alert)
    if rule is None:
        return None
    policy = get_action_policy(rule.action, alert.service)
    return RemediationProposal(
        incident_id=alert.incident_id,
        action=rule.action,
        target=alert.service,
        parameters={},
        reason=explain_decision(alert),
        advisory_risk=policy["risk"] if policy else "high",
        expected_side_effects=list(SIDE_EFFECTS[rule.action]),
    )