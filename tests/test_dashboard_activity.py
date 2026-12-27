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
def activity_data(monkeypatch):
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
                "agent_name": "Diagnoser",
                "response": "Worker process stopped.",
                "evidence": ["Health check failed."],
                "timestamp": "2026-12-22T10:01:00Z",
            }
        ]

    monkeypatch.setattr(
        services,
        "get_incident_agent_logs",
        get_logs,
    )

    return calls


def open_page():
    at = AppTest.from_file(APP, default_timeout=30).run()
    at.sidebar.radio[0].set_value("Agent Activity").run()
    return at


def test_agent_activity_page_loads(activity_data):
    at = open_page()

    assert not at.exception
    assert any("Agent Activity" in item.value for item in at.header)
    assert activity_data["incident_id"] == INCIDENT_ID


def test_agent_activity_displays_agent_records(activity_data):
    at = open_page()

    assert not at.exception
    assert any(
        "Agent execution history" in item.value
        for item in at.subheader
    )
    assert any(
        metric.label == "Recorded agent activities"
        and metric.value == "1"
        for metric in at.metric
    )
    assert len(at.dataframe) == 1


def test_agent_activity_handles_empty_logs(monkeypatch, activity_data):
    monkeypatch.setattr(
        services,
        "get_incident_agent_logs",
        lambda incident_id: [],
    )

    at = open_page()

    assert not at.exception
    assert any(
        "No agent activity has been recorded" in item.value
        for item in at.info
    )


def test_agent_activity_handles_service_error(monkeypatch, activity_data):
    def fail(incident_id):
        raise RuntimeError("Database unavailable")

    monkeypatch.setattr(
        services,
        "get_incident_agent_logs",
        fail,
    )

    at = open_page()

    assert not at.exception
    assert any(
        "Could not retrieve agent activity" in item.value
        for item in at.error
    )
