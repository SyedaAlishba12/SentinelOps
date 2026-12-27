from datetime import datetime, timezone
from uuid import uuid4

import pytest

from contracts.enums import (
    AlertType,
    ApprovalDecision,
    ServiceName,
)
from contracts.schemas import Alert
from sentinel_database import db
from supervisor import manual_approval
from supervisor.approval_graph import open_approval_graph


@pytest.fixture
def isolated_environment(tmp_path, monkeypatch):
    """Use temporary databases instead of real project data."""

    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(db, "_session_factory", None)

    database_path = tmp_path / "test_incidents.sqlite"
    checkpoint_path = tmp_path / "test_checkpoints.sqlite"

    db.configure_database(
        f"sqlite:///{database_path.as_posix()}"
    )

    def isolated_start_graph(state):
        config = {
            "configurable": {
                "thread_id": str(state["alert"].incident_id)
            }
        }

        with open_approval_graph(str(checkpoint_path)) as graph:
            return graph.invoke(state, config=config)

    monkeypatch.setattr(
        manual_approval,
        "start_approval_graph",
        isolated_start_graph,
    )

    yield

    if db._engine is not None:
        db._engine.dispose()


@pytest.fixture
def incident_id(isolated_environment):
    """Create a simulated incident in the temporary database."""

    incident_id = uuid4()

    alert = Alert(
        incident_id=incident_id,
        service=ServiceName.POSTGRES,
        alert_type=next(iter(AlertType)),
        severity="critical",
        description="Simulated service failure.",
        observed_measurements={},
        timestamp=datetime.now(timezone.utc),
    )

    assert db.save_incident(
        alert.model_dump(mode="json")
    ) is None

    return str(incident_id)


def run_helper(monkeypatch, incident_id, action, target, params="{}"):
    """Run the manual approval CLI without a separate process."""

    monkeypatch.setattr(
        "sys.argv",
        [
            "manual_approval",
            "--incident-id", incident_id,
            "--action", action,
            "--target", target,
            "--params", params,
        ],
    )

    return manual_approval.main()


def test_high_risk_creates_approval(
    incident_id, monkeypatch, capsys
):
    result = run_helper(
        monkeypatch,
        incident_id,
        "restart_container",
        "postgres",
    )

    assert result == 0

    approvals = db.list_approvals(incident_id=incident_id)

    assert len(approvals) == 1
    assert approvals[0].status == ApprovalDecision.PENDING
    assert approvals[0].risk == "high"

    output = capsys.readouterr().out

    assert "Approval request submitted." in output
    assert str(approvals[0].approval_id) in output


def test_low_risk_requires_no_approval(
    incident_id, monkeypatch, capsys
):
    result = run_helper(
        monkeypatch,
        incident_id,
        "restart_container",
        "banking-api",
    )

    assert result == 0
    assert db.list_approvals(incident_id=incident_id) == []

    output = capsys.readouterr().out

    assert "without approval" in output


def test_forbidden_action_is_denied(
    incident_id, monkeypatch, capsys
):
    result = run_helper(
        monkeypatch,
        incident_id,
        "rollback_deployment",
        "redis",
    )

    assert result == 1
    assert db.list_approvals(incident_id=incident_id) == []

    output = capsys.readouterr().out

    assert "not approved by the policy" in output


def test_unknown_incident_fails(
    isolated_environment, monkeypatch, capsys
):
    result = run_helper(
        monkeypatch,
        str(uuid4()),
        "restart_container",
        "postgres",
    )

    assert result == 1

    error = capsys.readouterr().err

    assert "Incident not found" in error


def test_invalid_json_fails(
    incident_id, monkeypatch, capsys
):
    result = run_helper(
        monkeypatch,
        incident_id,
        "restart_container",
        "postgres",
        params="{invalid}",
    )

    assert result == 1
    assert db.list_approvals(incident_id=incident_id) == []

    assert "Request failed" in capsys.readouterr().err


def test_non_object_parameters_fail(
    incident_id, monkeypatch, capsys
):
    result = run_helper(
        monkeypatch,
        incident_id,
        "restart_container",
        "postgres",
        params="[]",
    )

    assert result == 1

    error = capsys.readouterr().err

    assert "Parameters must be a JSON object" in error