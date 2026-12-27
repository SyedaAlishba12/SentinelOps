"""Tests for the incident report generator (Member 4)."""

import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from reports.incident_report import EVALUATION_NOTES, generate_incident_report  # noqa: E402
from sentinel_database import db  # noqa: E402
from sentinel_database import (  # noqa: E402
    save_agent_log,
    save_approval,
    save_escalation,
    save_incident,
    save_recovery_log,
    timeout_approval_if_pending,
    update_incident_status,
)


@pytest.fixture(autouse=True)
def fresh_db(tmp_path):
    db.configure_database(f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    yield


def make_incident(service="payment-worker", alert_type="SERVICE_DOWN") -> str:
    incident_id = str(uuid.uuid4())
    assert save_incident(
        {
            "incident_id": incident_id,
            "service": service,
            "alert_type": alert_type,
            "severity": "high",
            "description": "Payment worker is not running",
            "observed_measurements": {"container_status": "exited"},
            "recent_deployment": False,
            "timestamp": "2026-12-20T10:00:00+00:00",
        }
    ) is None
    return incident_id


def diagnosis(incident_id, root_cause="WORKER_STOPPED", timestamp="2026-12-20T10:00:30+00:00"):
    save_agent_log(
        incident_id,
        "diagnoser",
        {
            "incident_id": incident_id,
            "root_cause": root_cause,
            "confidence": 0.95,
            "evidence": ["Container status is exited", "No recent worker processing activity"],
            "investigation_history": ["Checked container", "Reviewed logs"],
        },
        timestamp=timestamp,
    )


def test_resolved_incident_report_contains_the_full_story():
    incident_id = make_incident()
    diagnosis(incident_id)
    save_agent_log(
        incident_id,
        "remediator",
        {
            "action": "restart_container",
            "target": "payment-worker",
            "reason": "Worker container is stopped",
            "advisory_risk": "low",
        },
        timestamp="2026-12-20T10:00:45+00:00",
    )
    save_recovery_log(
        incident_id,
        "restart_container",
        "payment-worker",
        execution_result={"success": True},
        health_check_result={"healthy": True, "recovered": True},
        recovery_timestamp="2026-12-20T10:01:10+00:00",
    )
    update_incident_status(incident_id, "RESOLVED")

    result = generate_incident_report(incident_id)
    assert result["ok"]
    report = result["report"]
    assert report.startswith(f"# Incident Report {incident_id}")
    for expected in (
        "payment-worker",
        "SERVICE_DOWN",
        "container_status",
        "WORKER_STOPPED",
        "Container status is exited",
        "Checked container",
        "restart_container",
        "Worker container is stopped",
        "Recovery was confirmed by deterministic health checks",
        "No approval was requested.",
    ):
        assert expected in report
    summary = result["summary"]
    assert summary["status"] == "RESOLVED"
    assert summary["final_root_cause"] == "WORKER_STOPPED"
    assert summary["diagnosis_attempts"] == 1
    assert summary["recovery_confirmed"] is True
    assert summary["escalated"] is False
    assert summary["approval_requests"] == 0


def test_approval_rejection_timeout_and_escalation_are_reported():
    from datetime import datetime, timezone

    incident_id = make_incident("banking-api", "ERROR_RATE_HIGH")
    diagnosis(incident_id, "BAD_DEPLOYMENT")

    first = save_approval(
        {
            "incident_id": incident_id,
            "action": "rollback_deployment",
            "target": "banking-api",
            "parameters": {},
            "requested_at": datetime.now(timezone.utc).isoformat(),
        }
    )["approval"]["approval_id"]
    save_approval(
        {
            "approval_id": first,
            "status": "REJECTED",
            "approver": "admin",
            "decided_at": datetime.now(timezone.utc).isoformat(),
            "decision_reason": "Too risky right now",
        }
    )
    second = save_approval(
        {
            "incident_id": incident_id,
            "action": "rollback_deployment",
            "target": "banking-api",
            "parameters": {},
            "requested_at": "2026-12-20T10:03:00+00:00",
        }
    )["approval"]["approval_id"]
    assert timeout_approval_if_pending(second) is True

    save_escalation(
        {
            "incident_id": incident_id,
            "reason": "APPROVAL_TIMEOUT",
            "recommended_investigation": "Review the latest banking-api deployment.",
            "last_health_state": {"healthy": False},
        }
    )
    update_incident_status(incident_id, "ESCALATED")

    result = generate_incident_report(incident_id)
    report = result["report"]
    assert "REJECTED" in report and "TIMED_OUT" in report
    assert "Too risky right now" in report
    assert "Escalated to a human (APPROVAL_TIMEOUT)" in report
    assert "Review the latest banking-api deployment." in report
    assert "fixed policy table" in report
    assert result["summary"]["approval_requests"] == 2
    assert result["summary"]["escalated"] is True
    assert result["summary"]["recovery_attempts"] == 0
    # 30 seconds waited on the rejection, plus however long the timeout took to record.
    assert result["summary"]["approval_wait_seconds"] >= 30


def test_resolved_without_health_confirmation_is_not_called_confirmed():
    incident_id = make_incident()
    update_incident_status(incident_id, "RESOLVED")
    result = generate_incident_report(incident_id)
    assert "no health-check confirmation was recorded" in result["report"]
    assert result["summary"]["recovery_confirmed"] is False


def test_failed_recovery_and_open_incident():
    incident_id = make_incident()
    save_recovery_log(
        incident_id,
        "restart_container",
        "payment-worker",
        execution_result={"success": True},
        health_check_result={"healthy": False, "recovered": False},
    )
    result = generate_incident_report(incident_id)
    assert "Not finished yet (status DETECTED)" in result["report"]
    assert "not recovered" in result["report"]


def test_timeline_is_in_time_order():
    incident_id = make_incident()
    diagnosis(incident_id, timestamp="2026-12-20T10:00:30+00:00")
    save_recovery_log(incident_id, "restart_container", "payment-worker",
                      health_check_result={"recovered": True},
                      recovery_timestamp="2026-12-20T10:01:10+00:00")
    report = generate_incident_report(incident_id)["report"]
    timeline = report.split("## Timeline")[1]
    assert timeline.index("Incident detected") < timeline.index("Diagnoser concluded") < timeline.index("Recovery action")


def test_workflow_data_and_evaluation_notes_are_optional_extras():
    incident_id = make_incident()
    plain = generate_incident_report(incident_id)["report"]
    assert "Evaluation notes" not in plain

    full = generate_incident_report(
        incident_id,
        workflow_data={"final_status": "RESOLVED", "retry_count": 1, "notes": "demo run"},
        include_evaluation_notes=True,
    )["report"]
    assert "Supervisor final status: RESOLVED" in full and "demo run" in full
    for note in EVALUATION_NOTES:
        assert note in full


def test_unknown_incident_and_bad_id_return_error_dict():
    for bad in (str(uuid.uuid4()), "not-a-uuid"):
        result = generate_incident_report(bad)
        assert result["ok"] is False
        assert result["error_code"] == "INCIDENT_NOT_FOUND"


def test_table_cells_with_pipes_do_not_break_the_table():
    incident_id = make_incident()
    save_agent_log(
        incident_id,
        "remediator",
        {"action": "restart_container", "target": "payment-worker", "reason": "a | b\nc", "advisory_risk": "low"},
    )
    report = generate_incident_report(incident_id)["report"]
    assert "a \\| b c" in report
