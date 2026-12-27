import pytest

from monitor import monitoring as m


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    monkeypatch.setenv("MONITOR_MODE", "mock")  # these tests are about the mock only
    m.reset_mock_state()
    yield
    m.reset_mock_state()


def test_all_services_healthy_by_default():
    result = m.check_all_services()
    assert result["ok"] is True
    assert result["all_healthy"] is True
    assert set(result["services"]) == set(m.SERVICES)


def test_health_check_shape_matches_contract():
    r = m.run_health_check("payment-worker")
    assert {"service", "healthy", "status"} <= set(r)
    assert r["healthy"] is True and r["status"] == "running"


def test_simulated_stopped_worker_is_unhealthy():
    m.set_mock_service_state("payment-worker", "exited")
    r = m.run_health_check("payment-worker")
    assert r["healthy"] is False
    assert m.check_all_services()["all_healthy"] is False
    assert m.get_service_status()["services"]["payment-worker"]["running"] is False


@pytest.mark.parametrize("fn", [m.get_service_logs, m.fetch_metrics, m.inspect_container, m.run_health_check])
def test_unknown_service_returns_structured_error(fn):
    r = fn("not-a-service")
    assert r["ok"] is False
    assert r["error_code"] == "UNKNOWN_SERVICE"
    assert "message" in r


def test_mock_output_contains_no_scenario_words():
    text = str([m.get_service_logs(s) for s in m.SERVICES]).lower()
    for word in ("chaos", "scenario", "holdout", "ground"):
        assert word not in text
