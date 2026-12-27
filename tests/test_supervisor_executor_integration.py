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
from contracts.schemas import Alert, Diagnosis, RemediationProposal

from sentinel_database import db
from executor.executor import Executor
import supervisor.approval_graph as approval_graph
import supervisor.workflow as workflow


class FakeDocker:
    """Record Docker operations without touching real containers."""

    def __init__(self):
        self.events = []

    def restart(self, name):
        self.events.append(("restart", name))
        return "running"


@pytest.fixture
def isolated_database(tmp_path, monkeypatch):
    """Use temporary incident and checkpoint databases."""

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
    "target,decision,healthy,expected_status,expected_restarts",
    [
        (
            ServiceName.PAYMENT_WORKER,
            None,
            True,
            IncidentStatus.RESOLVED,
            1,
        ),
        (
            ServiceName.POSTGRES,
            ApprovalDecision.APPROVED,
            True,
            IncidentStatus.RESOLVED,
            1,
        ),
        (
            ServiceName.POSTGRES,
            ApprovalDecision.REJECTED,
            True,
            IncidentStatus.ESCALATED,
            0,
        ),
        (
            ServiceName.POSTGRES,
            ApprovalDecision.TIMED_OUT,
            True,
            IncidentStatus.ESCALATED,
            0,
        ),
        (
            ServiceName.PAYMENT_WORKER,
            None,
            False,
            IncidentStatus.FAILED,
            1,
        ),
    ],
)
def test_supervisor_with_real_executor(
    isolated_database,
    tmp_path,
    monkeypatch,
    target,
    decision,
    healthy,
    expected_status,
    expected_restarts,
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

    docker = FakeDocker()

    # Real Executor with real database approval gateway.
    executor = Executor(
        docker_ops=docker,
        audit_path=tmp_path / "audit.jsonl",
        lock_path=tmp_path / "executor.lock",
        lock_timeout=2.0,
    )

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

    def fake_health_check(service):
        assert service == target.value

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
        executor.execute_fix,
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

    assert result["status"] == expected_status.value, result

    assert len(docker.events) == expected_restarts

    if expected_restarts:
        assert docker.events == [
            ("restart", target.value)
        ]

        assert result["verification"]["healthy"] == healthy

    if decision == ApprovalDecision.APPROVED:
        approval_id = result["approval_id"]
        assert approval_id is not None

        record = db.get_approval(approval_id)

        assert record is not None
        assert record.consumed_at is not None

        # An approval must not authorize a second execution.
        repeated = executor.execute_fix(
            incident_id=str(incident_id),
            action=RecoveryAction.RESTART_CONTAINER.value,
            target=target.value,
            parameters={},
            approval_id=approval_id,
        )

        assert repeated.get("ok") is False
        assert repeated["error_code"] == "APPROVAL_ALREADY_CONSUMED"
        assert len(docker.events) == 1

    if decision == ApprovalDecision.REJECTED:
        assert result["error_code"] == "APPROVAL_REJECTED"

    if decision == ApprovalDecision.TIMED_OUT:
        assert result["error_code"] == "APPROVAL_TIMED_OUT"
