from contextlib import contextmanager
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from contracts.enums import (
    AlertType,
    ApprovalDecision,
    IncidentStatus,
    RecoveryAction,
    RootCause,
    ServiceName,
)
from contracts.schemas import (
    Alert,
    Diagnosis,
    ExecutorResult,
    RemediationProposal,
)
from sentinel_database import db
import supervisor.approval_graph as approval_graph
import supervisor.workflow as workflow


@pytest.fixture
def isolated_database(tmp_path, monkeypatch):
    """Use temporary databases instead of project databases."""
    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(db, "_session_factory", None)

    database_path = tmp_path / "incidents.sqlite"
    db.configure_database(f"sqlite:///{database_path.as_posix()}")

    original_open_graph = approval_graph.open_approval_graph
    checkpoint_path = str(tmp_path / "checkpoints.sqlite")

    @contextmanager
    def temporary_graph():
        with original_open_graph(checkpoint_path) as graph:
            yield graph

    monkeypatch.setattr(
        approval_graph,
        "open_approval_graph",
        temporary_graph,
    )

    yield

    if db._engine is not None:
        db._engine.dispose()


@pytest.mark.parametrize(
    "target,decision,healthy,expected_status,should_execute",
    [
        (
            ServiceName.PAYMENT_WORKER,
            None,
            True,
            IncidentStatus.RESOLVED,
            True,
        ),
        (
            ServiceName.POSTGRES,
            ApprovalDecision.APPROVED,
            True,
            IncidentStatus.RESOLVED,
            True,
        ),
        (
            ServiceName.POSTGRES,
            ApprovalDecision.REJECTED,
            True,
            IncidentStatus.ESCALATED,
            False,
        ),
        (
            ServiceName.POSTGRES,
            ApprovalDecision.TIMED_OUT,
            True,
            IncidentStatus.ESCALATED,
            False,
        ),
        (
            ServiceName.PAYMENT_WORKER,
            None,
            False,
            IncidentStatus.FAILED,
            True,
        ),
    ],
)
def test_complete_workflow(
    isolated_database,
    monkeypatch,
    target,
    decision,
    healthy,
    expected_status,
    should_execute,
):
    incident_id = uuid4()

    alert = Alert(
        incident_id=incident_id,
        service=target,
        alert_type=next(iter(AlertType)),
        severity="critical",
        description="Simulated service failure.",
        observed_measurements={},
        timestamp=datetime.now(timezone.utc),
    )

    root_cause = next(
        cause for cause in RootCause
        if cause != RootCause.UNKNOWN
    )

    diagnosis = Diagnosis(
        incident_id=incident_id,
        root_cause=root_cause,
        confidence=0.95,
        evidence=["Simulated failure detected."],
        investigation_history=["Checked simulated metrics."],
    )

    proposal = RemediationProposal(
        incident_id=incident_id,
        action=RecoveryAction.RESTART_CONTAINER,
        target=target,
        parameters={},
        reason="Simulated recovery.",
        advisory_risk="low",
        expected_side_effects=[],
    )

    calls = []

    def fake_diagnose(alert_data):
        return {
            "ok": True,
            "diagnosis": diagnosis.model_dump(mode="json"),
        }

    def fake_propose(diagnosis_data, alert=None):
        return {
            "ok": True,
            "proposal": proposal.model_dump(mode="json"),
        }

    def fake_execute(
        incident_id,
        action,
        target,
        parameters,
        approval_id=None,
    ):
        calls.append({
            "incident_id": incident_id,
            "approval_id": approval_id,
        })

        return ExecutorResult(
            incident_id=incident_id,
            action=action,
            target=target,
            success=True,
            message="Simulated execution.",
            executed_at=datetime.now(timezone.utc),
        ).model_dump(mode="json")

    def fake_health_check(service):
        return {
            "healthy": healthy,
            "checked_at": datetime.now(timezone.utc),
        }

    def fake_wait_for_approval(
        approval_id,
        timeout_seconds,
        poll_seconds,
    ):
        if decision == ApprovalDecision.TIMED_OUT:
            db.timeout_approval_if_pending(approval_id)
        else:
            result = db.save_approval({
                "approval_id": approval_id,
                "status": decision.value,
                "approver": "test_reviewer",
            })
            assert result["ok"] is True

        return db.get_approval(approval_id)

    monkeypatch.setattr(
        "agents.diagnoser.diagnose_incident",
        fake_diagnose,
    )
    monkeypatch.setattr(
        "agents.remediator.propose_fix",
        fake_propose,
    )
    monkeypatch.setattr(
        "executor.executor.execute_fix",
        fake_execute,
    )
    monkeypatch.setattr(
        workflow,
        "run_health_check",
        fake_health_check,
    )
    monkeypatch.setattr(
        workflow,
        "_wait_for_approval",
        fake_wait_for_approval,
    )

    result = workflow.run_incident_workflow(alert)

    assert result["status"] == expected_status.value
    assert bool(calls) == should_execute

    if decision == ApprovalDecision.APPROVED:
        assert result["approval_id"] is not None
        assert calls[0]["approval_id"] == result["approval_id"]

    if decision is None:
        assert calls[0]["approval_id"] is None

    if decision == ApprovalDecision.REJECTED:
        assert result["error_code"] == "APPROVAL_REJECTED"

    if decision == ApprovalDecision.TIMED_OUT:
        assert result["error_code"] == "APPROVAL_TIMED_OUT"

    if should_execute:
        assert result["verification"]["healthy"] == healthy
def test_unsafe_proposal_escalates_without_execution(
    isolated_database,
    monkeypatch,
):
    incident_id = uuid4()

    alert = Alert(
        incident_id=incident_id,
        service=ServiceName.REDIS,
        alert_type=AlertType.SERVICE_DOWN,
        severity="critical",
        description="Simulated Redis failure.",
        observed_measurements={},
        timestamp=datetime.now(timezone.utc),
    )

    diagnosis = Diagnosis(
        incident_id=incident_id,
        root_cause=RootCause.REDIS_UNAVAILABLE,
        confidence=0.95,
        evidence=["Simulated Redis failure."],
        investigation_history=["Checked Redis health."],
    )

    # This action-target combination is NOT in the fixed policy.
    proposal = RemediationProposal(
        incident_id=incident_id,
        action=RecoveryAction.ROLLBACK_DEPLOYMENT,
        target=ServiceName.REDIS,
        parameters={},
        reason="Simulated unsafe recovery proposal.",
        advisory_risk="low",
        expected_side_effects=[],
    )

    execution_calls = []

    def fake_diagnose(alert_data):
        return {
            "ok": True,
            "diagnosis": diagnosis.model_dump(mode="json"),
        }

    def fake_propose(diagnosis_data, alert=None):
        return {
            "ok": True,
            "proposal": proposal.model_dump(mode="json"),
        }

    def fake_execute(*args, **kwargs):
        execution_calls.append((args, kwargs))
        raise AssertionError("Executor must not run for a denied action.")

    monkeypatch.setattr(
        "agents.diagnoser.diagnose_incident",
        fake_diagnose,
    )
    monkeypatch.setattr(
        "agents.remediator.propose_fix",
        fake_propose,
    )
    monkeypatch.setattr(
        "executor.executor.execute_fix",
        fake_execute,
    )

    result = workflow.run_incident_workflow(alert)

    assert result["status"] == IncidentStatus.ESCALATED.value
    assert result["error_code"] == "ACTION_NOT_ALLOWED"
    assert execution_calls == []

def test_no_safe_alternative_escalates_without_execution(
    isolated_database,
    monkeypatch,
):
    incident_id = uuid4()

    alert = Alert(
        incident_id=incident_id,
        service=ServiceName.BANKING_API,
        alert_type=AlertType.HIGH_LATENCY,
        severity="critical",
        description="Simulated slow database query.",
        observed_measurements={},
        timestamp=datetime.now(timezone.utc),
    )

    diagnosis = Diagnosis(
        incident_id=incident_id,
        root_cause=RootCause.SLOW_DATABASE_QUERY,
        confidence=0.95,
        evidence=["A database query is responding slowly."],
        investigation_history=["Checked service health."],
    )

    execution_calls = []

    def fake_diagnose(alert_data):
        return {
            "ok": True,
            "diagnosis": diagnosis.model_dump(mode="json"),
        }

    def fake_propose(diagnosis_data, alert=None):
        return {
            "ok": False,
            "error_code": "NO_SAFE_ALTERNATIVE",
            "message": "No safe recovery action is available.",
        }

    def fake_execute(*args, **kwargs):
        execution_calls.append((args, kwargs))
        raise AssertionError(
            "Executor must not run without a safe proposal."
        )

    monkeypatch.setattr(
        "agents.diagnoser.diagnose_incident",
        fake_diagnose,
    )

    monkeypatch.setattr(
        "agents.remediator.propose_fix",
        fake_propose,
    )

    monkeypatch.setattr(
        "executor.executor.execute_fix",
        fake_execute,
    )

    result = workflow.run_incident_workflow(alert)

    assert result["status"] == IncidentStatus.ESCALATED.value
    assert result["error_code"] == "NO_SAFE_ALTERNATIVE"
    assert execution_calls == []