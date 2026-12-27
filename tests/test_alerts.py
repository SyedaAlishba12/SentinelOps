"""AlertManager tests: pure logic, fake clock, synthetic observations."""
import json
import re
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from monitor.alerts import (AlertManager, AlertType, DeploymentTracker, Thresholds,
                            dependency_evidence, detect)

T0 = datetime(2026, 12, 19, 10, 0, 0, tzinfo=timezone.utc)
OLD = "2026-12-19T08:00:00.000Z"        # container created 2 h before T0 -> not a recent deployment


def obs(status="running", health=None, cpu=5.0, mem=10.0, api=None, image="img1", created=OLD):
    return {"container_status": status, "health": health, "cpu_percent": cpu,
            "memory_percent": mem, "api": api, "image_id": image, "created_at": created}


def healthy(service="redis"):
    return {"service": service, "healthy": True, "status": "running"}


def all_ok(**over):
    base = {"postgres": obs(health=healthy("postgres")), "redis": obs(health=healthy("redis")),
            "banking-api": obs(health=healthy("banking-api"), api={"samples": 10, "error_rate": 0.0, "latency_ms": 20}),
            "payment-worker": obs(health=healthy("payment-worker"))}
    base.update(over)
    return base


class Sim:
    """Drives an AlertManager poll by poll, 5 s apart."""
    def __init__(self, logs=None, **kw):
        self.n = 0
        self.mgr = AlertManager(log_provider=(lambda s: (logs or {}).get(s, [])), **kw)

    @property
    def now(self):
        return T0 + timedelta(seconds=5 * self.n)

    def poll(self, observations):
        alerts = self.mgr.evaluate(observations, self.now)
        self.n += 1
        return alerts

    def poll_many(self, observations, times):
        out = []
        for _ in range(times):
            out += self.poll(observations)
        return out


# ---------------------------------------------------------------- basics
def test_healthy_system_raises_nothing():
    assert Sim().poll_many(all_ok(), 10) == []


def test_service_down_needs_two_consecutive_polls():
    sim = Sim()
    down = all_ok(**{"payment-worker": obs("exited")})
    assert sim.poll(down) == []
    alerts = sim.poll(down)
    assert len(alerts) == 1 and alerts[0]["alert_type"] == "SERVICE_DOWN"


def test_alert_matches_contract_and_is_symptom_only():
    sim = Sim()
    alerts = sim.poll_many(all_ok(redis=obs("exited")), 2)
    a = alerts[0]
    assert set(a) == {"incident_id", "service", "alert_type", "severity", "description",
                      "observed_measurements", "recent_deployment", "related_to_incident_id", "timestamp"}
    uuid.UUID(a["incident_id"])
    assert a["service"] == "redis" and a["severity"] == "high"
    assert a["observed_measurements"] == {"container_status": "exited"}
    assert a["related_to_incident_id"] is None
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", a["timestamp"])
    text = json.dumps(a).lower()
    for word in ("chaos", "scenario", "holdout", "ground", "root_cause", "injected"):
        assert word not in text


def test_unknown_docker_state_is_not_treated_as_down():
    sim = Sim()
    assert sim.poll_many(all_ok(redis=obs("docker_unavailable")), 5) == []


# ---------------------------------------------------------------- dedup / lifecycle
def test_one_active_incident_per_service_no_repeat_alerts():
    sim = Sim()
    down = all_ok(redis=obs("exited"))
    assert len(sim.poll_many(down, 20)) == 1
    assert len(sim.mgr.active_incidents()) == 1


def test_incident_closes_after_clean_polls_and_cooldown_blocks_flapping():
    sim = Sim()
    down, up = all_ok(redis=obs("exited")), all_ok()
    first = sim.poll_many(down, 2)[0]
    sim.poll_many(up, 3)                                  # 3 clean polls -> closed
    assert sim.mgr.active_incidents() == [] and sim.mgr.closed[0]["incident_id"] == first["incident_id"]
    assert sim.poll_many(down, 4) == []                   # still inside the 60 s cooldown
    later = sim.poll_many(down, 10)                       # cooldown over -> a NEW incident
    assert len(later) == 1 and later[0]["incident_id"] != first["incident_id"]


def test_explicit_close_incident():
    sim = Sim()
    a = sim.poll_many(all_ok(redis=obs("exited")), 2)[0]
    assert sim.mgr.close_incident(a["incident_id"], sim.now) is True
    assert sim.mgr.active_incidents() == []
    assert sim.mgr.close_incident("nope", sim.now) is False


# ---------------------------------------------------------------- thresholds / debounce
def test_single_cpu_spike_is_ignored_but_sustained_cpu_alerts():
    sim = Sim()
    assert sim.poll(all_ok(**{"banking-api": obs(health=healthy(), cpu=95.0)})) == []
    assert sim.poll(all_ok()) == []
    sim = Sim()
    alerts = sim.poll_many(all_ok(**{"banking-api": obs(health=healthy(), cpu=95.0)}), 3)
    assert [a["alert_type"] for a in alerts] == ["HIGH_CPU"]
    assert alerts[0]["observed_measurements"] == {"cpu_percent": 95.0, "threshold": 80.0}
    assert alerts[0]["severity"] == "medium"


def test_high_memory_alert():
    sim = Sim()
    alerts = sim.poll_many(all_ok(**{"banking-api": obs(health=healthy(), mem=92.0)}), 3)
    assert alerts[0]["alert_type"] == "HIGH_MEMORY"


def test_high_latency_alert():
    api = {"samples": 10, "error_rate": 0.0, "latency_ms": 2300}
    sim = Sim()
    alerts = sim.poll_many(all_ok(**{"banking-api": obs(health=healthy(), api=api)}), 3)
    assert alerts[0]["alert_type"] == "HIGH_LATENCY"
    assert alerts[0]["observed_measurements"]["latency_ms"] == 2300


def test_priority_when_everything_is_wrong_at_once():
    api = {"samples": 10, "error_rate": 0.0, "latency_ms": 2300}
    bad = obs(health=healthy(), cpu=99.0, mem=95.0, api=api)
    alerts = Sim().poll_many(all_ok(**{"banking-api": bad}), 3)
    assert [a["alert_type"] for a in alerts] == ["HIGH_MEMORY"]       # memory outranks cpu and latency


def test_http_500s_are_error_rate_not_failing_health_check():
    health = {"service": "banking-api", "healthy": False, "status": "unhealthy", "http_status": 500}
    api = {"samples": 10, "error_rate": 0.6, "latency_ms": None}
    sim = Sim()
    alerts = sim.poll_many(all_ok(**{"banking-api": obs(health=health, api=api)}), 3)
    assert [a["alert_type"] for a in alerts] == ["ERROR_RATE_HIGH"]
    assert alerts[0]["observed_measurements"] == {"error_rate": 0.6, "threshold": 0.2, "samples": 10}


def test_error_rate_needs_enough_samples():
    api = {"samples": 3, "error_rate": 1.0, "latency_ms": None}
    health = {"service": "banking-api", "healthy": False, "status": "unhealthy", "http_status": 500}
    assert Sim().poll_many(all_ok(**{"banking-api": obs(health=health, api=api)}), 6) == []


def test_unreachable_while_container_running_is_failing_health_check():
    health = {"service": "banking-api", "healthy": False, "status": "unreachable"}
    alerts = Sim().poll_many(all_ok(**{"banking-api": obs(health=health)}), 3)
    assert [a["alert_type"] for a in alerts] == ["HEALTH_CHECK_FAILING"]
    assert alerts[0]["observed_measurements"] == {"health_status": "unreachable"}


def test_custom_thresholds():
    th = Thresholds(cpu_percent=50.0)
    sim = Sim(thresholds=th)
    assert sim.poll_many(all_ok(**{"banking-api": obs(health=healthy(), cpu=60.0)}), 3)[0]["alert_type"] == "HIGH_CPU"


# ---------------------------------------------------------------- dependency attribution
REDIS_ERR = ["2026-12-19 worker error: Error 111 connecting to redis:6379. Connection refused."]
UNHEALTHY_WORKER = {"service": "payment-worker", "healthy": False, "status": "unhealthy"}


def test_running_dependent_with_evidence_attaches_to_dependency_incident():
    sim = Sim(logs={"payment-worker": REDIS_ERR})
    worker = obs(health=UNHEALTHY_WORKER)
    alerts = sim.poll_many(all_ok(redis=obs("exited"), **{"payment-worker": worker}), 6)
    redis_alert = next(a for a in alerts if a["service"] == "redis")
    attached = [a for a in alerts if a["service"] == "payment-worker"]
    assert len(alerts) == 2 and len(attached) == 1                  # attached ONCE, no second incident
    assert attached[0]["related_to_incident_id"] == redis_alert["incident_id"]
    assert attached[0]["incident_id"] == redis_alert["incident_id"]  # same incident, evidence update
    assert len(sim.mgr.active_incidents()) == 1                      # still ONE incident
    assert sim.mgr.active_incidents()[0]["attached"] == ["payment-worker"]


def test_stopped_dependent_is_independent_even_when_dependency_is_down():
    """worker stopped + redis unavailable = TWO incidents."""
    sim = Sim(logs={"payment-worker": REDIS_ERR})
    alerts = sim.poll_many(all_ok(redis=obs("exited"), **{"payment-worker": obs("exited")}), 4)
    assert {a["service"] for a in alerts} == {"redis", "payment-worker"}
    assert all(a["related_to_incident_id"] is None for a in alerts)
    assert len({a["incident_id"] for a in alerts}) == 2
    assert len(sim.mgr.active_incidents()) == 2


def test_running_dependent_without_evidence_is_independent():
    sim = Sim(logs={"payment-worker": ["worker idle, nothing to do"]})
    alerts = sim.poll_many(all_ok(redis=obs("exited"), **{"payment-worker": obs(health=UNHEALTHY_WORKER)}), 6)
    assert {a["service"] for a in alerts} == {"redis", "payment-worker"}
    assert all(a["related_to_incident_id"] is None for a in alerts)


def test_no_attachment_when_dependency_has_no_incident():
    sim = Sim(logs={"payment-worker": REDIS_ERR})
    alerts = sim.poll_many(all_ok(**{"payment-worker": obs(health=UNHEALTHY_WORKER)}), 3)
    assert len(alerts) == 1 and alerts[0]["related_to_incident_id"] is None


def test_attached_dependent_gets_grace_period_when_dependency_recovers():
    sim = Sim(logs={"payment-worker": REDIS_ERR})
    worker = obs(health=UNHEALTHY_WORKER)
    sim.poll_many(all_ok(redis=obs("exited"), **{"payment-worker": worker}), 4)
    # redis recovers, the worker needs a little longer to settle
    assert sim.poll_many(all_ok(**{"payment-worker": worker}), 3) == []
    assert sim.mgr.active_incidents() == []
    assert sim.poll_many(all_ok(**{"payment-worker": worker}), 4) == []   # grace: no instant new incident


def test_dependency_incident_is_created_before_dependent_in_same_poll():
    """Both confirmed on the very same poll: redis is processed first, so the worker attaches."""
    th = Thresholds(required_polls={t: 1 for t in AlertType})
    sim = Sim(logs={"payment-worker": REDIS_ERR}, thresholds=th)
    alerts = sim.poll(all_ok(redis=obs("exited"), **{"payment-worker": obs(health=UNHEALTHY_WORKER)}))
    assert [a["service"] for a in alerts] == ["redis", "payment-worker"]
    assert alerts[1]["related_to_incident_id"] == alerts[0]["incident_id"]


def test_dependency_evidence_function():
    assert dependency_evidence("redis", ["ConnectionError: Error 111 connecting to redis. Connection refused"])
    assert dependency_evidence("postgres", ["psycopg2.OperationalError: could not connect to server"])
    assert not dependency_evidence("redis", ["connected to redis ok"])
    assert not dependency_evidence("redis", ["database error"])     # error word but wrong dependency
    assert not dependency_evidence("redis", [])


# ---------------------------------------------------------------- recent_deployment
def test_recent_deployment_true_when_image_changes():
    sim = Sim()
    sim.poll(all_ok())                                           # first sighting of img1
    new_api = obs(health=healthy(), image="img2", created="2026-12-19T10:00:04.000Z", cpu=99.0)
    alerts = sim.poll_many(all_ok(**{"banking-api": new_api}), 3)
    assert alerts[0]["recent_deployment"] is True


def test_recent_deployment_false_for_old_container():
    alerts = Sim().poll_many(all_ok(redis=obs("exited")), 2)
    assert alerts[0]["recent_deployment"] is False               # container is 2 h old


def test_recent_deployment_false_again_after_ten_minutes():
    tracker = DeploymentTracker(window_seconds=600)
    tracker.observe("banking-api", "img1", T0)
    tracker.observe("banking-api", "img2", T0 + timedelta(seconds=10))
    created = "2026-12-19T10:00:10.000Z"
    assert tracker.recent_deployment("banking-api", created, T0 + timedelta(minutes=5)) is True
    assert tracker.recent_deployment("banking-api", created, T0 + timedelta(minutes=11)) is False


def test_recent_deployment_none_when_unknown():
    tracker = DeploymentTracker()
    fresh_container = "2026-12-19T09:59:00.000Z"
    assert tracker.recent_deployment("banking-api", fresh_container, T0) is None          # never observed
    tracker.observe("banking-api", "img1", T0)                                           # monitor started AFTER creation
    assert tracker.recent_deployment("banking-api", fresh_container, T0) is None
    assert tracker.recent_deployment("banking-api", None, T0) is None                    # no creation time


def test_recent_deployment_false_when_recreated_with_same_image():
    tracker = DeploymentTracker()
    tracker.observe("banking-api", "img1", T0)
    recreated = "2026-12-19T10:03:00.000Z"
    assert tracker.recent_deployment("banking-api", recreated, T0 + timedelta(minutes=4)) is False


def test_deployment_tracker_persists_across_restarts(tmp_path):
    path = tmp_path / "state" / "monitor_state.json"
    DeploymentTracker(path).observe("banking-api", "img1", T0)
    again = DeploymentTracker(path)
    again.observe("banking-api", "img2", T0 + timedelta(seconds=30))
    assert again.recent_deployment("banking-api", "2026-12-19T10:00:30.000Z", T0 + timedelta(minutes=1)) is True
    assert json.loads(path.read_text())["banking-api"]["image_id"] == "img2"


def test_detect_returns_none_without_status():
    assert detect("redis", {}, Thresholds()) is None
