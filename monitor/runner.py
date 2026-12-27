"""The Monitor loop (Member 3): observe -> evaluate -> alert.

  ObservationCollector  gathers container state, CPU/memory, health-check results and the
                        API probe window (read-only Docker access via docker_reader).
  Monitor               polls on an interval, feeds observations to AlertManager and hands
                        every alert to `on_alert` (Member 1's run_incident_workflow later).

Run it by hand while you inject failures:   python -m monitor
"""
from __future__ import annotations

import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Callable

from monitor import docker_reader, health_checks
from monitor.alerts import PROCESS_ORDER, AlertManager, DeploymentTracker, Thresholds

# Behavioural health checks are not free (the worker check creates a real test transfer),
# so each service has its own minimum interval between full checks.
HEALTH_INTERVAL_SECONDS = {"banking-api": 5, "postgres": 5, "redis": 5, "payment-worker": 30}
PROBE_WINDOW = 10


class ObservationCollector:
    def __init__(self, health_interval: dict | None = None, clock: Callable[[], float] = time.monotonic):
        self.health_interval = health_interval or HEALTH_INTERVAL_SECONDS
        self._clock = clock
        self._health_cache: dict = {}
        self._probes: deque = deque(maxlen=PROBE_WINDOW)   # banking-api: "ok" | "error" | "unreachable"

    def _health(self, service: str) -> tuple[dict, bool]:
        """Returns (result, fresh). Reuses a recent result for services with a longer interval."""
        cached = self._health_cache.get(service)
        if cached and self._clock() - cached[0] < self.health_interval.get(service, 5):
            return cached[1], False
        result = health_checks.run_health_check(service)
        self._health_cache[service] = (self._clock(), result)
        return result, True

    def _observe_one(self, service: str) -> dict:
        info = docker_reader.get_container_info(service)
        obs = {"service": service, "container_status": info["status"], "docker_health": info["health"],
               "image_id": info["image_id"], "created_at": info["created_at"],
               "cpu_percent": None, "memory_percent": None, "memory_mb": None,
               "health": None, "api": None}
        if info["status"] != "running":
            return obs
        obs.update(docker_reader.get_container_stats(service))
        obs["health"], fresh = self._health(service)
        if service == "banking-api" and fresh:
            code = obs["health"].get("http_status")
            self._probes.append("ok" if obs["health"].get("healthy") else
                                "error" if code and code >= 500 else "unreachable")
        if service == "banking-api":
            n = len(self._probes)
            obs["api"] = {"samples": n,
                          "error_rate": round(self._probes.count("error") / n, 3) if n else 0.0,
                          "latency_ms": obs["health"].get("latency_ms")}
        return obs

    def collect(self) -> dict:
        with ThreadPoolExecutor(max_workers=len(PROCESS_ORDER)) as pool:
            return dict(zip(PROCESS_ORDER, pool.map(self._observe_one, PROCESS_ORDER)))


class Monitor:
    def __init__(self, on_alert: Callable[[dict], None], collector=None, manager: AlertManager | None = None,
                 interval: float = 5.0, state_file: str | None = "data/monitor_state.json",
                 thresholds: Thresholds | None = None, on_update: Callable[[dict], None] | None = None):
        """on_alert  -> a NEW incident (start one workflow).
        on_update -> a dependent-service symptom attached to an EXISTING incident (alert carries
                     related_to_incident_id). Never start a workflow for these. If on_update is not
                     given, attached symptoms are sent to on_alert instead - check related_to_incident_id."""
        th = thresholds or Thresholds()
        self.collector = collector or ObservationCollector()
        self.manager = manager or AlertManager(
            th, DeploymentTracker(state_file, th.deployment_window_seconds),
            log_provider=lambda svc: docker_reader.get_recent_logs(svc, tail=100))
        self.on_alert = on_alert
        self.on_update = on_update
        self.interval = interval
        self.errors: list[str] = []

    def poll_once(self, now: datetime | None = None) -> list[dict]:
        now = now or datetime.now(timezone.utc)
        alerts = self.manager.evaluate(self.collector.collect(), now)
        for alert in alerts:
            handler = self.on_update if (alert["related_to_incident_id"] and self.on_update) else self.on_alert
            try:
                handler(alert)
            except Exception as exc:  # a broken consumer must never stop monitoring
                self.errors.append(f"on_alert failed: {type(exc).__name__}")
        return alerts

    def run(self, stop_event=None, max_polls: int | None = None) -> None:
        polls = 0
        while not (stop_event and stop_event.is_set()):
            started = time.monotonic()
            self.poll_once()
            polls += 1
            if max_polls is not None and polls >= max_polls:
                return
            time.sleep(max(0.0, self.interval - (time.monotonic() - started)))
