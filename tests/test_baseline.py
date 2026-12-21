import itertools
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest

from baseline.rules import RULE_TABLE, explain_decision, find_rule, propose_remediation
from contracts.enums import AlertType, RecoveryAction, ServiceName
from contracts.policy import is_action_allowed
from contracts.schemas import Alert, RemediationProposal

RESTART = RecoveryAction.RESTART_CONTAINER
ROLLBACK = RecoveryAction.ROLLBACK_DEPLOYMENT


def make_alert(alert_type, service, recent_deployment=None, description="anything", measurements=None):
    return Alert(
        incident_id=uuid.uuid4(),
        service=service,
        alert_type=alert_type,
        severity="high",
        description=description,
        observed_measurements=measurements or {},
        recent_deployment=recent_deployment,
        timestamp=datetime.now(timezone.utc),
    )


def expected_action(alert_type, service, recent_deployment):
    """The rule table from the project document, written out independently."""
    if alert_type in (AlertType.SERVICE_DOWN, AlertType.HIGH_CPU, AlertType.HIGH_MEMORY):
        return RESTART
    if alert_type in (AlertType.ERROR_RATE_HIGH, AlertType.HEALTH_CHECK_FAILING):
        if service == ServiceName.BANKING_API and recent_deployment is True:
            return ROLLBACK
    return None  # HIGH_LATENCY, other symptoms, and rollback without a recent deployment


@pytest.mark.parametrize(
    "alert_type, service, recent",
    list(itertools.product(AlertType, ServiceName, (True, False, None))),
)
def test_every_symptom_service_combination_matches_the_document(alert_type, service, recent):
    proposal = propose_remediation(make_alert(alert_type, service, recent))
    expected = expected_action(alert_type, service, recent)
    if expected is None:
        assert proposal is None
    else:
        assert proposal is not None
        assert proposal.action == expected
        assert proposal.target == service


def test_the_rule_table_is_frozen():
    # If this fails, the table was edited. It must not change after results are seen.
    assert [
        (r.alert_type, tuple(r.services), r.action, r.requires_recent_deployment)
        for r in RULE_TABLE
    ] == [
        (AlertType.SERVICE_DOWN, tuple(ServiceName), RESTART, False),
        (AlertType.HIGH_CPU, tuple(ServiceName), RESTART, False),
        (AlertType.HIGH_MEMORY, tuple(ServiceName), RESTART, False),
        (AlertType.ERROR_RATE_HIGH, (ServiceName.BANKING_API,), ROLLBACK, True),
        (AlertType.HEALTH_CHECK_FAILING, (ServiceName.BANKING_API,), ROLLBACK, True),
    ]


def test_bad_deployment_is_rolled_back():
    p = propose_remediation(make_alert(AlertType.ERROR_RATE_HIGH, ServiceName.BANKING_API, True))
    assert p.action == ROLLBACK and p.target == ServiceName.BANKING_API


def test_wrong_configuration_has_no_baseline_rule():
    # ERROR_RATE_HIGH without a recent deployment
    for recent in (False, None):
        assert propose_remediation(make_alert(AlertType.ERROR_RATE_HIGH, ServiceName.BANKING_API, recent)) is None


def test_slow_query_has_no_baseline_rule():
    assert propose_remediation(make_alert(AlertType.HIGH_LATENCY, ServiceName.BANKING_API, False)) is None


def test_memory_problem_gets_a_restart():
    p = propose_remediation(make_alert(AlertType.HIGH_MEMORY, ServiceName.BANKING_API, False))
    assert p.action == RESTART


def test_every_proposal_is_allowed_by_the_fixed_policy():
    for alert_type, service, recent in itertools.product(AlertType, ServiceName, (True, False)):
        p = propose_remediation(make_alert(alert_type, service, recent))
        if p is not None:
            assert is_action_allowed(p.action, p.target)


def test_proposal_is_a_valid_contract_object_with_the_alert_incident():
    alert = make_alert(AlertType.SERVICE_DOWN, ServiceName.POSTGRES)
    p = propose_remediation(alert)
    assert isinstance(p, RemediationProposal)
    assert p.incident_id == alert.incident_id
    assert p.parameters == {}
    assert p.advisory_risk == "high"  # taken from the fixed policy for postgres
    assert p.expected_side_effects


def test_advisory_risk_comes_from_the_fixed_policy():
    low = propose_remediation(make_alert(AlertType.SERVICE_DOWN, ServiceName.REDIS))
    high = propose_remediation(make_alert(AlertType.ERROR_RATE_HIGH, ServiceName.BANKING_API, True))
    assert low.advisory_risk == "low" and high.advisory_risk == "high"


def test_decision_ignores_descriptions_and_measurements():
    a = make_alert(AlertType.HIGH_CPU, ServiceName.PAYMENT_WORKER, description="cpu at 99%", measurements={"cpu": 99})
    b = make_alert(AlertType.HIGH_CPU, ServiceName.PAYMENT_WORKER, description="totally different", measurements={"x": 1})
    pa, pb = propose_remediation(a), propose_remediation(b)
    assert (pa.action, pa.target, pa.reason) == (pb.action, pb.target, pb.reason)


def test_same_alert_always_gives_the_same_answer():
    alert = make_alert(AlertType.SERVICE_DOWN, ServiceName.REDIS)
    first = propose_remediation(alert)
    for _ in range(5):
        assert propose_remediation(alert) == first


def test_explanations_name_the_rule_or_the_missing_rule():
    rule_text = explain_decision(make_alert(AlertType.SERVICE_DOWN, ServiceName.REDIS))
    assert "restart_container(redis)" in rule_text
    none_text = explain_decision(make_alert(AlertType.HIGH_LATENCY, ServiceName.BANKING_API))
    assert "No baseline rule" in none_text and "escalate" in none_text
    assert find_rule(make_alert(AlertType.HIGH_LATENCY, ServiceName.BANKING_API)) is None


def test_baseline_never_sees_scenario_or_fault_information():
    source = (Path(__file__).resolve().parent.parent / "baseline" / "rules.py").read_text().lower()
    for word in ("fault_hooks", "chaos", "holdout", "hold-out", "scenario", "ground truth"):
        assert word not in source