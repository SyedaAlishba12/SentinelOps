from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from dashboard import services

APP = str(
    Path(__file__).resolve().parent.parent
    / "dashboard"
    / "app.py"
)

INCIDENT_ID = "12345678-1234-5678-1234-567812345678"

SAMPLE_INCIDENT = {
    "incident_id": INCIDENT_ID,
    "service": "payment-worker",
    "alert_type": "SERVICE_DOWN",
    "severity": "HIGH",
    "description": "Payment worker is not responding.",
    "status": "DETECTED",
    "recent_deployment": False,
    "alert": {"service": "payment-worker"},
    "created_at": "2026-12-22T10:00:00+00:00",
    "resolved_at": None,
}


@pytest.fixture(autouse=True)
def sample_mode(monkeypatch):
    monkeypatch.setenv("DASHBOARD_MODE", "sample")


@pytest.fixture
def incident_data(monkeypatch):
    calls = {}

    def get_incidents(filters=None):
        calls["filters"] = filters
        return [SAMPLE_INCIDENT]

    def get_incident(incident_id):
        calls["incident_id"] = incident_id
        return SAMPLE_INCIDENT

    def get_agent_logs(incident_id):
        return [
            {
                "agent_name": "Diagnoser",
                "response": "Worker process stopped.",
                "evidence": ["Worker health check failed."],
                "timestamp": "2026-12-22T10:01:00+00:00",
            }
        ]

    def get_recovery_logs(incident_id):
        return [
            {
                "executed_action": "restart_container",
                "target": "payment-worker",
                "parameters": {},
                "execution_result": {"ok": True},
                "health_check_result": {"healthy": True},
                "recovery_timestamp": "2026-12-22T10:02:00+00:00",
            }
        ]

    monkeypatch.setattr(services, "get_incidents", get_incidents)
    monkeypatch.setattr(services, "get_incident", get_incident)
    monkeypatch.setattr(
        services, "get_incident_agent_logs", get_agent_logs
    )
    monkeypatch.setattr(
        services, "get_incident_recovery_logs", get_recovery_logs
    )

    return calls


def open_page():
    at = AppTest.from_file(APP, default_timeout=30).run()
    at.sidebar.radio[0].set_value("Incident History").run()
    return at


def test_incident_history_page_loads(incident_data):
    at = open_page()

    assert not at.exception
    assert any(
        "Incident History" in item.value for item in at.header
    )
    assert {m.label: m.value for m in at.metric} == {
        "Total incidents": "1",
        "Active workflows": "1",
        "Resolved": "0",
        "Escalated": "0",
    }


def test_incident_details_and_logs_are_displayed(incident_data):
    at = open_page()

    assert not at.exception
    assert any(
        "Incident details" in item.value for item in at.subheader
    )
    assert any(
        "Agent activity" in item.value for item in at.subheader
    )
    assert any(
        "Recovery history" in item.value for item in at.subheader
    )
    assert incident_data["incident_id"] == INCIDENT_ID


def test_filters_are_passed_to_database_service(incident_data):
    at = open_page()

    at.selectbox[0].set_value("DETECTED").run()

    assert incident_data["filters"]["status"] == "DETECTED"
    assert incident_data["filters"]["limit"] == 100


def test_empty_incident_list_is_handled(monkeypatch):
    monkeypatch.setattr(services, "get_incidents", lambda filters=None: [])

    at = open_page()

    assert not at.exception
    assert any("No incidents found" in item.value for item in at.info)


def test_database_error_is_displayed(monkeypatch):
    def fail(filters=None):
        raise RuntimeError("Database unavailable")

    monkeypatch.setattr(services, "get_incidents", fail)

    at = open_page()

    assert not at.exception
    assert any(
        "Could not retrieve incidents" in item.value
        for item in at.error
    )
