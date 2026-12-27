"""Tests for search_past_incidents (Member 4)."""

import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sentinel_database import db  # noqa: E402
from sentinel_database import (  # noqa: E402
    save_agent_log,
    save_incident,
    save_recovery_log,
    search_past_incidents,
    update_incident_status,
)


@pytest.fixture(autouse=True)
def fresh_db(tmp_path):
    db.configure_database(f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    yield


def add_incident(service, alert_type, description, timestamp, root_cause=None, evidence=None,
                 action=None, recovered=None, status="RESOLVED"):
    incident_id = str(uuid.uuid4())
    assert save_incident(
        {
            "incident_id": incident_id,
            "service": service,
            "alert_type": alert_type,
            "severity": "high",
            "description": description,
            "observed_measurements": {},
            "timestamp": timestamp,
        }
    ) is None
    if root_cause:
        save_agent_log(
            incident_id,
            "diagnoser",
            {"incident_id": incident_id, "root_cause": root_cause, "confidence": 0.9,
             "evidence": evidence or [], "investigation_history": []},
        )
    if action:
        target = service
        save_recovery_log(
            incident_id, action, target,
            execution_result={"success": True},
            health_check_result={"healthy": recovered, "recovered": recovered},
        )
    update_incident_status(incident_id, status)
    return incident_id


def test_matches_by_alert_type_and_text_and_reports_outcomes():
    worker = add_incident(
        "payment-worker", "SERVICE_DOWN", "Payment worker container is not running",
        "2026-12-01T10:00:00+00:00", "WORKER_STOPPED", ["Container status is exited"],
        action="restart_container", recovered=True,
    )
    add_incident("redis", "HIGH_MEMORY", "Redis memory climbing", "2026-12-02T10:00:00+00:00")

    result = search_past_incidents("SERVICE_DOWN payment worker not running", "payment-worker")
    assert result["ok"]
    assert [r["incident_id"] for r in result["results"]] == [worker]
    top = result["results"][0]
    assert top["diagnoses"][0]["root_cause"] == "WORKER_STOPPED"
    assert top["recovery_attempts"][0]["outcome"] == "worked"
    assert result["action_summary"]["restart_container:payment-worker"] == {
        "worked": 1, "failed": 0, "unknown": 0,
    }


def test_failed_recovery_is_reported_as_failed():
    add_incident(
        "banking-api", "ERROR_RATE_HIGH", "Error rate high on banking api",
        "2026-12-01T10:00:00+00:00", "BAD_DEPLOYMENT", ["Errors began after image change"],
        action="restart_container", recovered=False, status="FAILED",
    )
    result = search_past_incidents("ERROR_RATE_HIGH error rate", "banking-api")
    assert result["results"][0]["recovery_attempts"][0]["outcome"] == "failed"
    assert result["action_summary"]["restart_container:banking-api"]["failed"] == 1


def test_outcome_is_unknown_without_a_health_check_result():
    incident_id = add_incident("redis", "SERVICE_DOWN", "Redis is down", "2026-12-01T10:00:00+00:00")
    save_recovery_log(incident_id, "restart_container", "redis")
    result = search_past_incidents("SERVICE_DOWN redis", "redis")
    assert result["results"][0]["recovery_attempts"][0]["outcome"] == "unknown"


def test_service_filter_and_exclude_current_incident():
    a = add_incident("redis", "SERVICE_DOWN", "Redis is down", "2026-12-01T10:00:00+00:00")
    b = add_incident("redis", "SERVICE_DOWN", "Redis is down again", "2026-12-02T10:00:00+00:00")
    add_incident("postgres", "SERVICE_DOWN", "Postgres is down", "2026-12-03T10:00:00+00:00")

    only_redis = search_past_incidents("SERVICE_DOWN down", "redis")
    assert {r["incident_id"] for r in only_redis["results"]} == {a, b}

    without_current = search_past_incidents("SERVICE_DOWN down", "redis", exclude_incident_id=b)
    assert [r["incident_id"] for r in without_current["results"]] == [a]


def test_empty_query_returns_newest_incidents_of_the_service():
    add_incident("redis", "SERVICE_DOWN", "old", "2026-12-01T10:00:00+00:00")
    newer = add_incident("redis", "HIGH_MEMORY", "new", "2026-12-05T10:00:00+00:00")
    result = search_past_incidents("", "redis", limit=1)
    assert [r["incident_id"] for r in result["results"]] == [newer]


def test_unrelated_query_returns_nothing():
    add_incident("redis", "SERVICE_DOWN", "Redis is down", "2026-12-01T10:00:00+00:00")
    assert search_past_incidents("zebra giraffe")["results"] == []


def test_no_incidents_returns_empty_result():
    assert search_past_incidents("anything") == {"ok": True, "results": [], "action_summary": {}}


def test_invalid_inputs_return_error_dicts():
    assert search_past_incidents("x", "mysql")["error_code"] == "INVALID_INPUT"
    assert search_past_incidents("x", exclude_incident_id="nope")["error_code"] == "INVALID_INPUT"
    assert search_past_incidents(123)["error_code"] == "INVALID_INPUT"
    assert search_past_incidents("x", limit="many")["error_code"] == "INVALID_INPUT"


def test_ground_truth_style_fields_are_never_returned():
    add_incident("redis", "SERVICE_DOWN", "Redis is down", "2026-12-01T10:00:00+00:00", "REDIS_UNAVAILABLE")
    result = search_past_incidents("SERVICE_DOWN redis", "redis")
    text = str(result).lower()
    for forbidden in ("scenario", "ground_truth", "expected_root_cause"):
        assert forbidden not in text
