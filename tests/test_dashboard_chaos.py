from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from dashboard import services


APP = str(
    Path(__file__).resolve().parent.parent
    / "dashboard"
    / "app.py"
)


SAMPLE_SCENARIOS = {
    "ok": True,
    "scenarios": [
        {
            "scenario_id": "scenario-api-down",
            "title": "API Service Failure",
        },
        {
            "scenario_id": "scenario-worker-down",
            "title": "Worker Service Failure",
        },
    ],
}


@pytest.fixture(autouse=True)
def sample_mode(monkeypatch):
    monkeypatch.setenv("DASHBOARD_MODE", "sample")


@pytest.fixture
def chaos_services(monkeypatch):
    calls = {
        "injections": [],
        "resets": [],
    }

    monkeypatch.setattr(
        services,
        "get_chaos_scenarios",
        lambda: SAMPLE_SCENARIOS,
    )

    monkeypatch.setattr(
        services,
        "get_chaos_status",
        lambda: {
            "ok": True,
            "active": False,
            "run_id": None,
        },
    )

    def inject(scenario_ids, run_id=None):
        calls["injections"].append((scenario_ids, run_id))
        return {
            "ok": True,
            "run_id": run_id or "run-test-123",
            "injection_timestamp": "2026-12-22T10:00:00Z",
        }

    def reset(run_id=None):
        calls["resets"].append(run_id)
        return {
            "ok": True,
            "reset": True,
            "run_id": run_id,
            "seconds_to_healthy": 3.5,
        }

    monkeypatch.setattr(
        services,
        "inject_chaos_failure",
        inject,
    )

    monkeypatch.setattr(
        services,
        "reset_chaos_failure",
        reset,
    )

    return calls


def open_page():
    at = AppTest.from_file(APP, default_timeout=30).run()
    at.sidebar.radio[0].set_value("Chaos Testing").run()
    return at


def test_chaos_page_loads_and_displays_scenarios(chaos_services):
    at = open_page()

    assert not at.exception

    assert any(
        "Chaos Testing" in item.value
        for item in at.header
    )

    assert any(
        "Available scenarios" in item.value
        for item in at.subheader
    )

    assert len(at.multiselect) == 1

    assert set(at.multiselect[0].options) == {
        "API Service Failure (scenario-api-down)",
        "Worker Service Failure (scenario-worker-down)",
    }

    assert any(
        "No active chaos run" in item.value
        for item in at.success
    )


def test_active_run_prevents_new_injection(monkeypatch, chaos_services):
    monkeypatch.setattr(
        services,
        "get_chaos_status",
        lambda: {
            "ok": True,
            "active": True,
            "run_id": "run-existing",
        },
    )

    at = open_page()

    assert not at.exception

    assert any(
        "active or incomplete chaos run" in item.value
        for item in at.error
    )

    assert at.multiselect[0].disabled
    assert at.button[1].disabled

    assert chaos_services["injections"] == []


def test_injection_requires_scenario_and_confirmation(chaos_services):
    at = open_page()

    assert not at.exception

    assert at.button[1].disabled

    at.multiselect[0].set_value(
        ["scenario-api-down"]
    ).run()

    assert at.button[1].disabled

    assert chaos_services["injections"] == []


def test_successful_injection_displays_run_id(chaos_services):
    at = open_page()

    at.multiselect[0].set_value(
        ["scenario-api-down"]
    ).run()

    at.checkbox[0].set_value(True).run()

    at.button[1].click().run()

    assert not at.exception

    assert chaos_services["injections"] == [
        (["scenario-api-down"], None)
    ]

    assert any(
        "run-test-123" in item.value
        for item in at.success
    )


def test_custom_run_id_is_passed_to_injector(chaos_services):
    at = open_page()

    at.multiselect[0].set_value(
        ["scenario-worker-down"]
    ).run()

    at.text_input[0].set_value("manual-test-001").run()

    at.checkbox[0].set_value(True).run()

    at.button[1].click().run()

    assert chaos_services["injections"] == [
        (["scenario-worker-down"], "manual-test-001")
    ]


def test_failed_injection_displays_error(monkeypatch, chaos_services):
    def fail_injection(scenario_ids, run_id=None):
        return {
            "ok": False,
            "error_code": "TARGET_NOT_HEALTHY",
            "message": "Target service is not healthy.",
        }

    monkeypatch.setattr(
        services,
        "inject_chaos_failure",
        fail_injection,
    )

    at = open_page()

    at.multiselect[0].set_value(
        ["scenario-api-down"]
    ).run()

    at.checkbox[0].set_value(True).run()

    at.button[1].click().run()

    assert not at.exception

    assert any(
        "TARGET_NOT_HEALTHY" in item.value
        for item in at.error
    )


def test_successful_reset_displays_result(monkeypatch, chaos_services):
    monkeypatch.setattr(
        services,
        "get_chaos_status",
        lambda: {
            "ok": True,
            "active": True,
            "run_id": "run-reset-123",
        },
    )

    at = open_page()

    assert not at.exception

    at.checkbox[1].set_value(True).run()

    assert len(at.button) >= 3

    at.button[2].click().run()

    assert not at.exception

    assert chaos_services["resets"] == ["run-reset-123"]

    assert any(
        "Failure reset successfully" in item.value
        for item in at.success
    )


def test_failed_reset_displays_error(monkeypatch, chaos_services):
    monkeypatch.setattr(
        services,
        "get_chaos_status",
        lambda: {
            "ok": True,
            "active": True,
            "run_id": "run-reset-failed",
        },
    )

    monkeypatch.setattr(
        services,
        "reset_chaos_failure",
        lambda run_id=None: {
            "ok": False,
            "error_code": "RESET_INCOMPLETE",
            "message": "Some changes could not be undone.",
        },
    )

    at = open_page()

    assert not at.exception

    at.checkbox[1].set_value(True).run()

    at.button[2].click().run()

    assert any(
        "RESET_INCOMPLETE" in item.value
        for item in at.error
    )


def test_scenario_service_error_is_handled(monkeypatch, chaos_services):
    monkeypatch.setattr(
        services,
        "get_chaos_scenarios",
        lambda: {
            "ok": False,
            "error_code": "SERVICE_UNAVAILABLE",
            "message": "Scenario service unavailable.",
        },
    )

    at = open_page()

    assert not at.exception

    assert any(
        "Scenario service unavailable" in item.value
        for item in at.error
    )


def test_status_service_error_disables_injection(monkeypatch, chaos_services):
    monkeypatch.setattr(
        services,
        "get_chaos_status",
        lambda: {
            "ok": False,
            "error_code": "STATUS_UNAVAILABLE",
            "message": "Status unavailable.",
        },
    )

    at = open_page()

    assert not at.exception

    assert at.multiselect[0].disabled
    assert at.button[1].disabled

    assert any(
        "Reset is unavailable" in item.value
        for item in at.info
    )
