from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from dashboard.views import infrastructure


APP = str(
    Path(__file__).resolve().parent.parent
    / "dashboard"
    / "app.py"
)


@pytest.fixture(autouse=True)
def dashboard_modes(monkeypatch):
    monkeypatch.setenv("DASHBOARD_MODE", "sample")
    monkeypatch.setattr(
        infrastructure,
        "get_monitoring_mode",
        lambda: "mock",
    )


def open_page():
    at = AppTest.from_file(APP, default_timeout=30).run()
    at.sidebar.radio[0].set_value("Infrastructure").run()
    return at


def healthy_services():
    return {
        "ok": True,
        "all_healthy": True,
        "services": {
            name: {
                "service": name,
                "healthy": True,
                "status": "running",
                "checked_at": "2026-12-22T14:00:00Z",
            }
            for name in (
                "banking-api",
                "postgres",
                "redis",
                "payment-worker",
            )
        },
        "checked_at": "2026-12-22T14:00:00Z",
    }


def test_infrastructure_page_shows_all_healthy_services(monkeypatch):
    monkeypatch.setattr(
        infrastructure,
        "get_infrastructure_status",
        healthy_services,
    )

    at = open_page()

    assert not at.exception
    metrics = {m.label: m.value for m in at.metric}

    assert metrics["Total services"] == "4"
    assert metrics["Healthy"] == "4"
    assert metrics["Unhealthy"] == "0"
    assert metrics["Unknown"] == "0"

    assert len(at.dataframe) == 1
    assert set(at.dataframe[0].value["Service"]) == {
        "banking-api",
        "postgres",
        "redis",
        "payment-worker",
    }

    assert any(
        "All monitored services are healthy" in item.value
        for item in at.success
    )


def test_infrastructure_page_reports_an_unhealthy_service(monkeypatch):
    data = healthy_services()
    data["all_healthy"] = False
    data["services"]["redis"]["healthy"] = False
    data["services"]["redis"]["status"] = "unreachable"

    monkeypatch.setattr(
        infrastructure,
        "get_infrastructure_status",
        lambda: data,
    )

    at = open_page()

    assert not at.exception
    metrics = {m.label: m.value for m in at.metric}

    assert metrics["Healthy"] == "3"
    assert metrics["Unhealthy"] == "1"
    assert any(
        "one or more monitored services" in item.value.lower()
        for item in at.warning
    )


def test_infrastructure_page_displays_monitoring_errors(monkeypatch):
    monkeypatch.setattr(
        infrastructure,
        "get_infrastructure_status",
        lambda: {
            "ok": False,
            "error_code": "DOCKER_UNAVAILABLE",
            "message": "Docker is unavailable.",
        },
    )

    at = open_page()

    assert not at.exception
    assert any(
        "Docker is unavailable" in item.value
        for item in at.error
    )


def test_infrastructure_page_handles_invalid_service_data(monkeypatch):
    monkeypatch.setattr(
        infrastructure,
        "get_infrastructure_status",
        lambda: {
            "ok": True,
            "all_healthy": True,
            "services": [],
        },
    )

    at = open_page()

    assert not at.exception
    assert any(
        "No service health information" in item.value
        for item in at.warning
    )


def test_infrastructure_page_identifies_mock_mode(monkeypatch):
    monkeypatch.setattr(
        infrastructure,
        "get_infrastructure_status",
        healthy_services,
    )
    monkeypatch.setattr(
        infrastructure,
        "get_monitoring_mode",
        lambda: "mock",
    )

    at = open_page()

    assert not at.exception
    assert any(
        "Mock monitoring mode is active" in item.value
        for item in at.info
    )


def test_infrastructure_page_identifies_real_mode(monkeypatch):
    monkeypatch.setattr(
        infrastructure,
        "get_infrastructure_status",
        healthy_services,
    )
    monkeypatch.setattr(
        infrastructure,
        "get_monitoring_mode",
        lambda: "real",
    )

    at = open_page()

    assert not at.exception
    assert any(
        "Real monitoring mode is active" in item.value
        for item in at.success
    )
