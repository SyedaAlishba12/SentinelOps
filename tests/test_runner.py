"""Collector + Monitor loop tests (Docker and health checks are faked)."""
from datetime import datetime, timedelta, timezone

import pytest

from monitor import docker_reader, runner
from monitor.alerts import AlertManager, DeploymentTracker
from monitor.runner import Monitor, ObservationCollector

T0 = datetime(2026, 12, 19, 10, 0, 0, tzinfo=timezone.utc)


class FakeWorld:
    """Fake Docker + health checks the collector talks to."""
    def __init__(self):
        self.status = {s: "running" for s in runner.PROCESS_ORDER}
        self.health_calls = []
        self.api_http = 200
        self.api_latency = 20.0

    def info(self, name):
        return {"found": True, "status": self.status[name], "health": "healthy", "image": "x",
                "image_id": f"sha-{name}", "created_at": "2026-12-19T08:00:00.000Z",
                "started_at": None, "restart_count": 0, "error": None}

    def stats(self, name):
        return {"cpu_percent": 3.0, "memory_mb": 50.0, "memory_percent": 10.0}

    def health(self, service):
        self.health_calls.append(service)
        if service == "banking-api":
            ok = self.api_http == 200
            return {"service": service, "healthy": ok, "status": "running" if ok else "unhealthy",
                    "http_status": self.api_http, "latency_ms": self.api_latency}
        return {"service": service, "healthy": True, "status": "running"}


@pytest.fixture
def world(monkeypatch):
    w = FakeWorld()
    monkeypatch.setattr(docker_reader, "get_container_info", w.info)
    monkeypatch.setattr(docker_reader, "get_container_stats", w.stats)
    monkeypatch.setattr(runner.health_checks, "run_health_check", w.health)
    return w


def test_collect_returns_an_observation_per_service(world):
    obs = ObservationCollector().collect()
    assert list(obs) == list(runner.PROCESS_ORDER)
    assert obs["redis"]["container_status"] == "running" and obs["redis"]["cpu_percent"] == 3.0
    assert obs["banking-api"]["api"] == {"samples": 1, "error_rate": 0.0, "latency_ms": 20.0}
    assert obs["payment-worker"]["api"] is None


def test_stopped_container_is_not_probed(world):
    world.status["redis"] = "exited"
    obs = ObservationCollector().collect()
    assert obs["redis"]["container_status"] == "exited" and obs["redis"]["health"] is None
    assert "redis" not in world.health_calls


def test_api_error_rate_window(world):
    c = ObservationCollector(health_interval={s: 0 for s in runner.PROCESS_ORDER})
    for _ in range(6):
        c.collect()
    world.api_http = 500
    for _ in range(4):
        last = c.collect()
    assert last["banking-api"]["api"]["samples"] == 10
    assert last["banking-api"]["api"]["error_rate"] == 0.4


def test_slow_services_are_health_checked_less_often(world):
    clock = {"t": 0.0}
    c = ObservationCollector(clock=lambda: clock["t"])
    for _ in range(4):
        c.collect()
        clock["t"] += 5
    assert world.health_calls.count("payment-worker") == 1      # 30 s interval
    assert world.health_calls.count("redis") == 4               # 5 s interval


def test_monitor_end_to_end_stop_then_recover(world):
    alerts = []
    mon = Monitor(alerts.append, collector=ObservationCollector(health_interval={s: 0 for s in runner.PROCESS_ORDER}),
                  manager=AlertManager(deployments=DeploymentTracker()), state_file=None)
    for i in range(3):
        mon.poll_once(T0 + timedelta(seconds=5 * i))
    assert alerts == []
    world.status["payment-worker"] = "exited"
    for i in range(3, 8):
        mon.poll_once(T0 + timedelta(seconds=5 * i))
    assert [(a["service"], a["alert_type"]) for a in alerts] == [("payment-worker", "SERVICE_DOWN")]
    world.status["payment-worker"] = "running"
    for i in range(8, 12):
        mon.poll_once(T0 + timedelta(seconds=5 * i))
    assert mon.manager.active_incidents() == []


def test_broken_consumer_does_not_stop_the_monitor(world):
    def boom(alert):
        raise RuntimeError("supervisor offline")

    world.status["redis"] = "exited"
    mon = Monitor(boom, collector=ObservationCollector(), manager=AlertManager(deployments=DeploymentTracker()))
    mon.poll_once(T0)
    mon.poll_once(T0 + timedelta(seconds=5))
    assert mon.errors == ["on_alert failed: RuntimeError"]
    assert len(mon.manager.active_incidents()) == 1            # incident still tracked


def test_run_stops_after_max_polls(world):
    mon = Monitor(lambda a: None, collector=ObservationCollector(), interval=0,
                  manager=AlertManager(deployments=DeploymentTracker()))
    mon.run(max_polls=3)                                       # returns instead of looping forever


def test_attached_symptoms_go_to_on_update_not_on_alert(world):
    new, updates = [], []
    world.status["redis"] = "exited"
    mon = Monitor(new.append, on_update=updates.append, collector=ObservationCollector(health_interval={s: 0 for s in runner.PROCESS_ORDER}),
                  manager=AlertManager(deployments=DeploymentTracker(),
                                       log_provider=lambda s: ["Error connecting to redis: connection refused"]), state_file=None)
    world.health = lambda service: {"service": service, "healthy": service != "payment-worker", "status": "unhealthy"}
    runner.health_checks.run_health_check = world.health
    for i in range(6):
        mon.poll_once(T0 + timedelta(seconds=5 * i))
    assert [a["service"] for a in new] == ["redis"]
    assert [a["service"] for a in updates] == ["payment-worker"]
    assert updates[0]["related_to_incident_id"] == new[0]["incident_id"]
