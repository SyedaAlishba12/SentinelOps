"""Tests for Member 4's SQLite incident database (sentinel_database)."""

import sys
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sentinel_database import db  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_db(tmp_path):
    db.configure_database(f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    yield


def make_alert(**overrides) -> dict:
    alert = {
        "incident_id": str(uuid.uuid4()),
        "service": "payment-worker",
        "alert_type": "SERVICE_DOWN",
        "severity": "high",
        "description": "Payment worker is not running",
        "observed_measurements": {"container_status": "exited"},
        "recent_deployment": False,
        "related_to_incident_id": None,
        "timestamp": "2026-12-20T10:00:00+00:00",
    }
    alert.update(overrides)
    return alert


def new_incident(**overrides) -> str:
    alert = make_alert(**overrides)
    assert db.save_incident(alert) is None
    return alert["incident_id"]


def approval_request(incident_id: str, **overrides) -> dict:
    request = {
        "incident_id": incident_id,
        "action": "rollback_deployment",
        "target": "banking-api",
        "parameters": {},
    }
    request.update(overrides)
    return request


def create_approval(incident_id: str, **overrides) -> str:
    result = db.save_approval(approval_request(incident_id, **overrides))
    assert result["ok"], result
    return result["approval"]["approval_id"]


def approve(approval_id: str, approver: str = "admin") -> dict:
    return db.save_approval(
        {"approval_id": approval_id, "status": "APPROVED", "approver": approver}
    )


# ---------------------------------------------------------------- incidents

def test_save_incident_and_get():
    alert = make_alert()
    assert db.save_incident(alert) is None
    row = db.get_incident(alert["incident_id"])
    assert row["service"] == "payment-worker"
    assert row["status"] == "DETECTED"
    assert row["created_at"] == "2026-12-20T10:00:00+00:00"
    assert row["resolved_at"] is None
    assert row["alert"]["observed_measurements"] == {"container_status": "exited"}


def test_save_incident_accepts_uuid_objects_and_datetimes():
    alert = make_alert(
        incident_id=uuid.uuid4(),
        timestamp=datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc),
    )
    assert db.save_incident(alert) is None
    assert db.get_incident(alert["incident_id"]) is not None


def test_save_incident_is_idempotent():
    alert = make_alert()
    assert db.save_incident(alert) is None
    assert db.save_incident(alert) is None
    assert len(db.list_incidents()) == 1

def test_save_incident_reports_non_duplicate_integrity_error(monkeypatch):
    from sqlalchemy.exc import IntegrityError

    def fail_flush(self, *args, **kwargs):
        raise IntegrityError(
            "forced test failure",
            {},
            RuntimeError("simulated constraint failure"),
        )

    monkeypatch.setattr(db.Session, "flush", fail_flush)

    result = db.save_incident(make_alert())

    assert result["ok"] is False
    assert result["error_code"] == "DATABASE_ERROR"


def test_save_incident_rejects_invalid_alert():
    result = db.save_incident({"service": "banking-api"})
    assert result["ok"] is False
    assert result["error_code"] == "INVALID_ALERT"


def test_save_incident_rejects_unknown_service_and_naive_timestamp():
    assert db.save_incident(make_alert(service="mysql"))["error_code"] == "INVALID_ALERT"
    naive = make_alert(timestamp="2026-12-20T10:00:00")
    assert db.save_incident(naive)["error_code"] == "INVALID_ALERT"


def test_update_incident_status_sets_resolved_at_on_terminal_states():
    incident_id = new_incident()
    assert db.update_incident_status(incident_id, "INVESTIGATING")["ok"]
    assert db.get_incident(incident_id)["resolved_at"] is None
    assert db.update_incident_status(incident_id, "RESOLVED")["ok"]
    row = db.get_incident(incident_id)
    assert row["status"] == "RESOLVED"
    assert row["resolved_at"] is not None


def test_update_incident_status_errors():
    assert db.update_incident_status(str(uuid.uuid4()), "RESOLVED")["error_code"] == "INCIDENT_NOT_FOUND"
    incident_id = new_incident()
    assert db.update_incident_status(incident_id, "NOT_A_STATUS")["error_code"] == "INVALID_INPUT"
    assert db.update_incident_status("not-a-uuid", "RESOLVED")["error_code"] == "INVALID_INPUT"


def test_list_incidents_filters():
    a = new_incident(service="payment-worker")
    new_incident(service="redis", alert_type="HEALTH_CHECK_FAILING")
    db.update_incident_status(a, "ESCALATED")
    assert len(db.list_incidents()) == 2
    assert len(db.list_incidents({"service": "redis"})) == 1
    assert len(db.list_incidents({"status": "ESCALATED"})) == 1
    assert len(db.list_incidents({"alert_type": "SERVICE_DOWN"})) == 1
    assert len(db.list_incidents({"limit": 1})) == 1


def test_get_incident_unknown_or_bad_id_returns_none():
    assert db.get_incident(str(uuid.uuid4())) is None
    assert db.get_incident("nope") is None


# ---------------------------------------------------------------- approvals

def test_create_approval_is_pending_with_policy_risk():
    incident_id = new_incident()
    result = db.save_approval(approval_request(incident_id, risk="low"))  # agent risk ignored
    assert result["ok"] and result["created"]
    record = result["approval"]
    assert record["status"] == "PENDING"
    assert record["risk"] == "high"  # from contracts/policy.py, not the request
    assert record["decided_at"] is None and record["consumed_at"] is None
    assert record["requested_at"] is not None


def test_create_approval_rejected_by_policy_default_deny():
    incident_id = new_incident()
    result = db.save_approval(
        approval_request(incident_id, action="rollback_deployment", target="postgres")
    )
    assert result["error_code"] == "POLICY_DENIED"
    assert db.list_approvals(incident_id) == []


def test_create_approval_requires_existing_incident_and_pending_status():
    assert db.save_approval(approval_request(str(uuid.uuid4())))["error_code"] == "INCIDENT_NOT_FOUND"
    incident_id = new_incident()
    result = db.save_approval(approval_request(incident_id, status="APPROVED"))
    assert result["error_code"] == "INVALID_INITIAL_STATUS"


def test_create_approval_validates_inputs():
    incident_id = new_incident()
    assert db.save_approval(approval_request(incident_id, action="drop_database"))["error_code"] == "INVALID_INPUT"
    assert db.save_approval(approval_request(incident_id, parameters="x"))["error_code"] == "INVALID_INPUT"
    assert db.save_approval({"approval_id": "bad"})["error_code"] == "INVALID_APPROVAL_ID"


def test_get_approval_returns_timezone_aware_record():
    incident_id = new_incident()
    approval_id = create_approval(incident_id)
    record = db.get_approval(approval_id)
    assert record.status.value == "PENDING"
    assert record.requested_at.tzinfo is not None
    assert db.get_approval(str(uuid.uuid4())) is None
    assert db.get_approval("not-a-uuid") is None


def test_decision_updates_same_record_and_preserves_requested_at():
    incident_id = new_incident()
    approval_id = create_approval(incident_id)
    before = db.get_approval(approval_id)
    result = approve(approval_id, "admin")
    assert result["ok"] and result["created"] is False
    after = db.get_approval(approval_id)
    assert after.status.value == "APPROVED"
    assert after.approver == "admin"
    assert after.decided_at is not None
    assert after.requested_at == before.requested_at
    assert len(db.list_approvals(incident_id)) == 1  # no duplicate record


def test_decision_requires_approver_and_valid_status():
    incident_id = new_incident()
    approval_id = create_approval(incident_id)
    assert db.save_approval({"approval_id": approval_id, "status": "APPROVED"})["error_code"] == "MISSING_APPROVER"
    assert db.save_approval({"approval_id": approval_id, "status": "PENDING", "approver": "a"})["error_code"] == "INVALID_DECISION"
    assert db.save_approval({"approval_id": approval_id, "status": "MAYBE", "approver": "a"})["error_code"] == "INVALID_INPUT"


def test_decision_cannot_change_what_is_being_approved():
    incident_id = new_incident()
    approval_id = create_approval(incident_id)
    result = db.save_approval(
        {"approval_id": approval_id, "status": "APPROVED", "approver": "a", "target": "payment-worker"}
    )
    assert result["error_code"] == "APPROVAL_MISMATCH"
    assert db.get_approval(approval_id).status.value == "PENDING"


def test_only_pending_approval_can_receive_a_decision():
    incident_id = new_incident()
    approval_id = create_approval(incident_id)
    assert db.save_approval(
        {"approval_id": approval_id, "status": "REJECTED", "approver": "admin"}
    )["ok"]
    again = approve(approval_id)
    assert again["error_code"] == "APPROVAL_ALREADY_DECIDED"
    assert db.get_approval(approval_id).status.value == "REJECTED"


def test_consumed_approval_is_never_overwritten():
    incident_id = new_incident()
    approval_id = create_approval(incident_id)
    approve(approval_id)
    assert db.consume_approval(approval_id, incident_id, "rollback_deployment", "banking-api", {})
    result = db.save_approval(
        {"approval_id": approval_id, "status": "REJECTED", "approver": "admin"}
    )
    assert result["error_code"] == "APPROVAL_ALREADY_DECIDED"
    assert db.get_approval(approval_id).status.value == "APPROVED"


def test_new_request_after_rejection_creates_separate_record():
    incident_id = new_incident()
    first = create_approval(incident_id)
    db.save_approval({"approval_id": first, "status": "REJECTED", "approver": "admin", "decision_reason": "too risky"})
    second = create_approval(incident_id, action="restart_container", target="postgres")
    assert first != second
    records = db.list_approvals(incident_id)
    assert [r.status.value for r in records] == ["REJECTED", "PENDING"]
    assert db.get_approval_details(first)["decision_reason"] == "too risky"


def test_decision_reason_is_preserved_by_get_and_list():
    incident_id = new_incident()
    approval_id = create_approval(incident_id)
    db.save_approval({"approval_id": approval_id, "status": "REJECTED",
                      "approver": "admin", "decision_reason": "too risky"})
    assert db.get_approval(approval_id).decision_reason == "too risky"
    assert db.list_approvals(incident_id)[0].decision_reason == "too risky"


def test_list_approvals_status_filter():
    incident_id = new_incident()
    a = create_approval(incident_id)
    create_approval(incident_id, action="restart_container", target="postgres")
    approve(a)
    assert len(db.list_approvals(status="PENDING")) == 1
    assert len(db.list_approvals(status="APPROVED")) == 1
    assert len(db.list_approvals(incident_id=incident_id)) == 2


# ---------------------------------------------------------------- consume

def config_params(key="max_connections", version=1):
    return {"key": key, "version": version}


def test_consume_success_exactly_once():
    incident_id = new_incident()
    params = config_params()
    approval_id = create_approval(incident_id, action="update_approved_config", parameters=params)
    approve(approval_id)
    args = (approval_id, incident_id, "update_approved_config", "banking-api", params)
    assert db.consume_approval(*args) is True
    assert db.get_approval(approval_id).consumed_at is not None
    assert db.consume_approval(*args) is False  # never reusable


def test_consume_requires_approved_status():
    incident_id = new_incident()
    approval_id = create_approval(incident_id)
    args = (approval_id, incident_id, "rollback_deployment", "banking-api", {})
    assert db.consume_approval(*args) is False  # still PENDING
    db.save_approval({"approval_id": approval_id, "status": "REJECTED", "approver": "admin"})
    assert db.consume_approval(*args) is False  # REJECTED


def test_consume_rejects_timed_out_approval():
    incident_id = new_incident()
    approval_id = create_approval(incident_id)
    assert db.timeout_approval_if_pending(approval_id) is True
    assert db.consume_approval(approval_id, incident_id, "rollback_deployment", "banking-api", {}) is False


@pytest.mark.parametrize(
    "override",
    [
        {"incident_id": "other"},
        {"action": "restart_container"},
        {"target": "payment-worker"},
        {"parameters": {"key": "max_connections", "version": 2}},
        {"parameters": {"key": "other_key", "version": 1}},
        {"parameters": {"key": "max_connections", "version": "1"}},
        {"parameters": {"key": "max_connections", "version": 1, "extra": True}},
        {"parameters": {}},
    ],
)
def test_consume_requires_exact_match(override):
    incident_id = new_incident()
    params = config_params()
    approval_id = create_approval(incident_id, action="update_approved_config", parameters=params)
    approve(approval_id)
    args = {
        "approval_id": approval_id,
        "incident_id": incident_id,
        "action": "update_approved_config",
        "target": "banking-api",
        "parameters": params,
    }
    if override.get("incident_id") == "other":
        override = {"incident_id": str(uuid.uuid4())}
    args.update(override)
    assert db.consume_approval(**args) is False
    assert db.get_approval(approval_id).consumed_at is None  # still usable for the right action


def test_consume_parameter_key_order_does_not_matter():
    incident_id = new_incident()
    approval_id = create_approval(
        incident_id, action="update_approved_config", parameters={"key": "k", "version": 3}
    )
    approve(approval_id)
    assert db.consume_approval(
        approval_id, incident_id, "update_approved_config", "banking-api", {"version": 3, "key": "k"}
    ) is True


def test_consume_bad_input_returns_false():
    assert db.consume_approval("bad", "bad", "x", "y", {}) is False
    assert db.consume_approval(str(uuid.uuid4()), str(uuid.uuid4()), "restart_container", "redis", None) is False


def test_consume_race_only_one_winner():
    incident_id = new_incident()
    approval_id = create_approval(incident_id)
    approve(approval_id)
    results = []

    def worker():
        results.append(
            db.consume_approval(approval_id, incident_id, "rollback_deployment", "banking-api", {})
        )

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(True) == 1
    assert results.count(False) == 7


# ---------------------------------------------------------------- timeout

def test_timeout_changes_pending_to_timed_out():
    incident_id = new_incident()
    approval_id = create_approval(incident_id)
    assert db.timeout_approval_if_pending(approval_id) is True
    record = db.get_approval(approval_id)
    assert record.status.value == "TIMED_OUT"
    assert record.decided_at is not None


def test_timeout_never_overwrites_a_decision():
    incident_id = new_incident()
    approved = create_approval(incident_id)
    rejected = create_approval(incident_id, action="restart_container", target="postgres")
    approve(approved)
    db.save_approval({"approval_id": rejected, "status": "REJECTED", "approver": "admin"})
    assert db.timeout_approval_if_pending(approved) is False
    assert db.timeout_approval_if_pending(rejected) is False
    assert db.get_approval(approved).status.value == "APPROVED"
    assert db.get_approval(rejected).status.value == "REJECTED"


def test_timeout_twice_and_unknown_id_return_false():
    incident_id = new_incident()
    approval_id = create_approval(incident_id)
    assert db.timeout_approval_if_pending(approval_id) is True
    assert db.timeout_approval_if_pending(approval_id) is False
    assert db.timeout_approval_if_pending(str(uuid.uuid4())) is False
    assert db.timeout_approval_if_pending("bad") is False


def test_decision_after_timeout_is_refused():
    incident_id = new_incident()
    approval_id = create_approval(incident_id)
    db.timeout_approval_if_pending(approval_id)
    assert approve(approval_id)["error_code"] == "APPROVAL_ALREADY_DECIDED"


def test_approve_vs_timeout_race_has_one_outcome():
    for _ in range(10):
        incident_id = new_incident()
        approval_id = create_approval(incident_id)
        outcomes = {}

        def do_approve():
            outcomes["approve"] = approve(approval_id)["ok"]

        def do_timeout():
            outcomes["timeout"] = db.timeout_approval_if_pending(approval_id)

        threads = [threading.Thread(target=do_approve), threading.Thread(target=do_timeout)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert outcomes["approve"] != outcomes["timeout"]  # exactly one wins
        final = db.get_approval(approval_id).status.value
        assert final == ("APPROVED" if outcomes["approve"] else "TIMED_OUT")


# ---------------------------------------------------------------- logs

def test_agent_log_round_trip():
    incident_id = new_incident()
    result = db.save_agent_log(
        incident_id,
        "diagnoser",
        {"root_cause": "WORKER_STOPPED", "incident_id": uuid.UUID(incident_id)},
        evidence=["Container status is exited"],
    )
    assert result["ok"]
    logs = db.list_agent_logs(incident_id)
    assert logs[0]["agent_name"] == "diagnoser"
    assert logs[0]["response"]["root_cause"] == "WORKER_STOPPED"
    assert logs[0]["response"]["incident_id"] == incident_id
    assert logs[0]["evidence"] == ["Container status is exited"]


def test_logs_require_existing_incident():
    ghost = str(uuid.uuid4())
    assert db.save_agent_log(ghost, "diagnoser", {})["error_code"] == "INCIDENT_NOT_FOUND"
    assert db.save_recovery_log(ghost, "restart_container", "redis")["error_code"] == "INCIDENT_NOT_FOUND"
    assert db.save_escalation({"incident_id": ghost, "reason": "x"})["error_code"] == "INCIDENT_NOT_FOUND"


def test_recovery_log_round_trip():
    incident_id = new_incident()
    result = db.save_recovery_log(
        incident_id,
        "restart_container",
        "payment-worker",
        parameters={},
        execution_result={"success": True},
        health_check_result={"healthy": True, "recovered": True},
    )
    assert result["ok"]
    log = db.list_recovery_logs(incident_id)[0]
    assert log["executed_action"] == "restart_container"
    assert log["health_check_result"]["recovered"] is True
    assert db.save_recovery_log(incident_id, "format_disk", "redis")["error_code"] == "INVALID_INPUT"


def test_escalation_round_trip_returns_latest():
    incident_id = new_incident()
    assert db.get_escalation_details(incident_id) is None
    db.save_escalation({"incident_id": incident_id, "reason": "UNKNOWN_CAUSE"})
    db.save_escalation(
        {
            "incident_id": incident_id,
            "reason": "RETRY_LIMIT",
            "diagnosis_attempts": [{"root_cause": "UNKNOWN"}],
            "actions_proposed": [{"action": "restart_container"}],
            "last_health_state": {"healthy": False},
            "recommended_investigation": "Check worker logs manually.",
            "created_at": "2099-01-01T00:00:00+00:00",
        }
    )
    details = db.get_escalation_details(incident_id)
    assert details["reason"] == "RETRY_LIMIT"
    assert details["recommended_investigation"] == "Check worker logs manually."
    assert details["diagnosis_attempts"] == [{"root_cause": "UNKNOWN"}]
    assert db.save_escalation({"incident_id": incident_id})["error_code"] == "INVALID_INPUT"


def test_database_file_is_created_outside_banking_data(tmp_path):
    assert (tmp_path / "test.db").exists()

def test_timeout_escalates_pending_incident():
    incident_id = new_incident()

    db.update_incident_status(incident_id, "PENDING_APPROVAL")
    approval_id = create_approval(incident_id)

    assert db.timeout_approval_if_pending(approval_id) is True

    incident = db.get_incident(incident_id)

    assert incident["status"] == "ESCALATED"
    assert incident["resolved_at"] is not None


def test_timeout_preserves_resolved_incident():
    incident_id = new_incident()

    db.update_incident_status(incident_id, "RESOLVED")
    approval_id = create_approval(incident_id)

    before = db.get_incident(incident_id)

    assert db.timeout_approval_if_pending(approval_id) is True

    after = db.get_incident(incident_id)

    assert after["status"] == "RESOLVED"
    assert after["resolved_at"] == before["resolved_at"]


def test_timeout_preserves_incident_with_another_pending_approval():
    incident_id = new_incident()

    db.update_incident_status(incident_id, "PENDING_APPROVAL")

    first = create_approval(incident_id)
    second = create_approval(incident_id)

    assert db.timeout_approval_if_pending(first) is True

    assert db.get_approval(second).status.value == "PENDING"
    assert db.get_incident(incident_id)["status"] == "PENDING_APPROVAL"


def test_timeout_preserves_incident_with_unused_approval():
    incident_id = new_incident()

    db.update_incident_status(incident_id, "PENDING_APPROVAL")

    first = create_approval(incident_id)
    second = create_approval(incident_id)

    assert approve(second)["ok"] is True
    assert db.timeout_approval_if_pending(first) is True

    assert db.get_incident(incident_id)["status"] == "PENDING_APPROVAL"
