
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


@pytest.fixture(autouse=True)
def sample_mode(monkeypatch):
    monkeypatch.setenv("DASHBOARD_MODE", "sample")


@pytest.fixture
def recovery_data(monkeypatch):
    calls = {}

    monkeypatch.setattr(
        services,
        "get_incidents",
        lambda filters=None: [
            {
                "incident_id": INCIDENT_ID,
                "service": "payment-worker",
                "alert_type": "SERVICE_DOWN",
            }
        ],
    )

    def get_logs(incident_id):
        calls["incident_id"] = incident_id
        return [
            {
                "executed_action": "restart_container",
                "target": "payment-worker",
                "parameters": {},
                "execution_result": {"success": True},
                "health_check_result": {"healthy": True},
                "recovery_timestamp": "2026-12-22T10:02:00Z",
            }
        ]

    monkeypatch.setattr(
        services,
        "get_incident_recovery_logs",
        get_logs,
    )

    return calls


def open_page():
    at = AppTest.from_file(APP, default_timeout=30).run()
    at.sidebar.radio[0].set_value("Recovery Reports").run()
    return at


def test_recovery_reports_page_loads(recovery_data):
    at = open_page()

    assert not at.exception
    assert any("Recovery Reports" in item.value for item in at.header)
    assert recovery_data["incident_id"] == INCIDENT_ID


def test_recovery_reports_displays_execution_records(recovery_data):
    at = open_page()

    assert not at.exception
    assert any(
        "Recovery execution history" in item.value
        for item in at.subheader
    )
    assert {
        metric.label: metric.value for metric in at.metric
    } == {
        "Recovery actions": "1",
        "Successful recoveries": "1",
    }


def test_recovery_reports_excludes_unhealthy_service(
    monkeypatch, recovery_data
):
    monkeypatch.setattr(
        services,
        "get_incident_recovery_logs",
        lambda incident_id: [
            {
                "executed_action": "restart_container",
                "target": "payment-worker",
                "parameters": {},
                "execution_result": {"success": True},
                "health_check_result": {"healthy": False},
                "recovery_timestamp": "2026-12-22T10:02:00Z",
            }
        ],
    )

    at = open_page()

    assert not at.exception
    assert {
        metric.label: metric.value for metric in at.metric
    } == {
        "Recovery actions": "1",
        "Successful recoveries": "0",
    }


def test_recovery_reports_handles_empty_logs(monkeypatch, recovery_data):
    monkeypatch.setattr(
        services,
        "get_incident_recovery_logs",
        lambda incident_id: [],
    )

    at = open_page()

    assert not at.exception
    assert any(
        "No recovery activity has been recorded" in item.value
        for item in at.info
    )


def test_recovery_reports_handles_service_error(monkeypatch, recovery_data):
    def fail(incident_id):
        raise RuntimeError("Database unavailable")

    monkeypatch.setattr(
        services,
        "get_incident_recovery_logs",
        fail,
    )

    at = open_page()

    assert not at.exception
    assert any(
        "Could not retrieve recovery reports" in item.value
        for item in at.error
    )
