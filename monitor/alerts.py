"""Alert logic for the Monitor (Member 3). Pure logic: no Docker, no network, no clock.

The Monitor reports SYMPTOMS ONLY. It never decides a root cause and never sees
ground truth. This module turns observations into alerts:

  * thresholds + "sustained for N polls" debouncing
  * one active incident per service (deduplication)
  * cooldown after an incident closes (no flapping duplicates)
  * dependency attribution (Section 1H of the project document)
  * the recent_deployment flag (image changed within the last 10 minutes)

Alert contract (alert dict): incident_id, service, alert_type, severity, description,
observed_measurements, recent_deployment, related_to_incident_id, timestamp.

ATTACHED SYMPTOMS: when a dependent service's symptom is attached to its dependency's
existing incident, the alert carries the PARENT's incident_id and the same value in
related_to_incident_id. Consumers must treat related_to_incident_id != None as
"add evidence to that incident" and must NOT start a second workflow.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Callable

try:  # the single shared definition, once Member 1 has pushed contracts/
    from contracts.enums import AlertType, ServiceName
except ImportError:  # TEMPORARY copy of the document's enums - delete once contracts/ exists
    class AlertType(str, Enum):
        SERVICE_DOWN = "SERVICE_DOWN"
        HIGH_CPU = "HIGH_CPU"
        HIGH_MEMORY = "HIGH_MEMORY"
        HIGH_LATENCY = "HIGH_LATENCY"
        ERROR_RATE_HIGH = "ERROR_RATE_HIGH"
        HEALTH_CHECK_FAILING = "HEALTH_CHECK_FAILING"

    class ServiceName(str, Enum):
        BANKING_API = "banking-api"
        POSTGRES = "postgres"
        REDIS = "redis"
        PAYMENT_WORKER = "payment-worker"

# Dependencies are processed first, so a dependency's incident exists before its dependents
# are evaluated in the same poll.
PROCESS_ORDER = (ServiceName.POSTGRES.value, ServiceName.REDIS.value,
                 ServiceName.BANKING_API.value, ServiceName.PAYMENT_WORKER.value)

DEPENDENCIES = {
    ServiceName.BANKING_API.value: (ServiceName.POSTGRES.value, ServiceName.REDIS.value),
    ServiceName.PAYMENT_WORKER.value: (ServiceName.POSTGRES.value, ServiceName.REDIS.value),
}

# When several symptoms are confirmed for one service in the same poll, the first one wins.
ALERT_PRIORITY = (AlertType.SERVICE_DOWN, AlertType.ERROR_RATE_HIGH, AlertType.HEALTH_CHECK_FAILING,
                  AlertType.HIGH_MEMORY, AlertType.HIGH_CPU, AlertType.HIGH_LATENCY)

SEVERITY = {
    AlertType.SERVICE_DOWN: "high", AlertType.ERROR_RATE_HIGH: "high",
    AlertType.HEALTH_CHECK_FAILING: "high", AlertType.HIGH_MEMORY: "medium",
    AlertType.HIGH_CPU: "medium", AlertType.HIGH_LATENCY: "medium",
}

DESCRIPTIONS = {
    AlertType.SERVICE_DOWN: "Container is not running",
    AlertType.HIGH_CPU: "CPU usage above threshold",
    AlertType.HIGH_MEMORY: "Memory usage above threshold",
    AlertType.HIGH_LATENCY: "Response latency above threshold",
    AlertType.ERROR_RATE_HIGH: "Share of failing requests above threshold",
    AlertType.HEALTH_CHECK_FAILING: "Deterministic health check is failing",
}

# Words that, together with a dependency name, count as evidence that a running dependent
# service is degraded BECAUSE of that dependency.
DEPENDENCY_ALIASES = {
    ServiceName.POSTGRES.value: ("postgres", "psycopg", "operationalerror", "5432", "database"),
    ServiceName.REDIS.value: ("redis", "6379"),
}
ERROR_WORDS = ("refused", "could not connect", "unable to connect", "timed out", "timeout",
               "unavailable", "error", "exception", "failed", "reset by peer", "no route")


@dataclass
class Thresholds:
    cpu_percent: float = 80.0
    memory_percent: float = 85.0
    latency_ms: float = 1000.0
    error_rate: float = 0.20          # share of failing probes in the window
    min_error_samples: int = 5        # no error-rate alert before this many probes exist
    required_polls: dict = field(default_factory=lambda: {
        AlertType.SERVICE_DOWN: 2,    # consecutive polls a symptom must persist
        AlertType.ERROR_RATE_HIGH: 3, AlertType.HEALTH_CHECK_FAILING: 3,
        AlertType.HIGH_MEMORY: 3, AlertType.HIGH_CPU: 3, AlertType.HIGH_LATENCY: 3})
    recovery_clean_polls: int = 3     # clean polls before an incident is closed
    cooldown_seconds: float = 60.0    # quiet period after an incident closes
    deployment_window_seconds: float = 600.0   # "image changed within the last 10 minutes"


# ---------------------------------------------------------------- time helpers
def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


# ---------------------------------------------------------------- deployment flag
class DeploymentTracker:
    """recent_deployment = the service image changed within the last 10 minutes.

    True   a different image ID was observed within the window
    False  the container is older than the window (it cannot have been redeployed since), or it was
           recreated with the SAME image that we had already seen before
    None   not enough information (e.g. Monitor started right after a deploy)
    The same value is supplied to Manual, Baseline and SentinelOps.
    """

    def __init__(self, path: str | Path | None = None, window_seconds: float = 600.0):
        self.window = timedelta(seconds=window_seconds)
        self.path = Path(path) if path else None
        self._state: dict = {}
        if self.path and self.path.exists():
            try:
                self._state = json.loads(self.path.read_text())
            except (OSError, ValueError):
                self._state = {}

    def _save(self) -> None:
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self._state, indent=2))

    def observe(self, service: str, image_id: str | None, now: datetime) -> None:
        if not image_id:
            return
        seen = self._state.get(service)
        if seen is None:
            self._state[service] = {"image_id": image_id, "changed_at": None, "first_seen": iso(now)}
        elif seen["image_id"] != image_id:
            self._state[service] = {**seen, "image_id": image_id, "changed_at": iso(now)}
        else:
            return
        self._save()

    def recent_deployment(self, service: str, created_at: str | None, now: datetime) -> bool | None:
        created = parse_iso(created_at) if created_at else None
        if created and now - created > self.window:
            return False                          # container older than the window
        seen = self._state.get(service)
        if seen is None:
            return None
        if seen["changed_at"] and now - parse_iso(seen["changed_at"]) <= self.window:
            return True
        if created and parse_iso(seen["first_seen"]) <= created:
            return False                          # recreated, but with an image we already knew
        return None


# ---------------------------------------------------------------- detection
def detect(service: str, obs: dict, th: Thresholds) -> dict | None:
    """Symptoms visible in one observation: {AlertType: observed_measurements}.
    Returns None when the service cannot be observed (unknown is NOT down)."""
    status = obs.get("container_status")
    if status in (None, "docker_unavailable"):
        return None
    if status != "running":
        return {AlertType.SERVICE_DOWN: {"container_status": status}}

    breaches: dict = {}
    api = obs.get("api") or {}
    health = obs.get("health") or {}
    http_status = health.get("http_status") or 0

    if api.get("samples", 0) >= th.min_error_samples and api.get("error_rate", 0) >= th.error_rate:
        breaches[AlertType.ERROR_RATE_HIGH] = {
            "error_rate": api["error_rate"], "threshold": th.error_rate, "samples": api["samples"]}
    # HTTP 5xx answers are an error-rate symptom, not a failing health check.
    if health and health.get("healthy") is False and http_status < 500:
        m = {"health_status": health.get("status")}
        if health.get("test_transfer"):
            m["test_transfer"] = health["test_transfer"]
        breaches[AlertType.HEALTH_CHECK_FAILING] = m
    mem = obs.get("memory_percent")
    if mem is not None and mem >= th.memory_percent:
        breaches[AlertType.HIGH_MEMORY] = {"memory_percent": mem, "threshold": th.memory_percent}
    cpu = obs.get("cpu_percent")
    if cpu is not None and cpu >= th.cpu_percent:
        breaches[AlertType.HIGH_CPU] = {"cpu_percent": cpu, "threshold": th.cpu_percent}
    latency = api.get("latency_ms")
    if latency is not None and latency >= th.latency_ms:
        breaches[AlertType.HIGH_LATENCY] = {"latency_ms": latency, "threshold": th.latency_ms}
    return breaches


def dependency_evidence(dependency: str, log_lines: list[str]) -> bool:
    aliases = DEPENDENCY_ALIASES.get(dependency, (dependency,))
    for line in log_lines:
        low = line.lower()
        if any(a in low for a in aliases) and any(w in low for w in ERROR_WORDS):
            return True
    return False


# ---------------------------------------------------------------- manager
class AlertManager:
    def __init__(self, thresholds: Thresholds | None = None,
                 deployments: DeploymentTracker | None = None,
                 log_provider: Callable[[str], list[str]] | None = None,
                 id_factory: Callable[[], str] = lambda: str(uuid.uuid4())):
        self.th = thresholds or Thresholds()
        self.deployments = deployments or DeploymentTracker(window_seconds=self.th.deployment_window_seconds)
        self.log_provider = log_provider
        self._new_id = id_factory
        self._streak: dict = {}
        self._clean: dict = {}
        self._cooldown_until: dict = {}
        self._active: dict = {}
        self.closed: list = []

    # -- public -------------------------------------------------------
    def evaluate(self, observations: dict, now: datetime) -> list[dict]:
        """One poll. Returns the alerts to send to the Supervisor (possibly none)."""
        alerts: list[dict] = []
        for service in PROCESS_ORDER:
            obs = observations.get(service)
            if not obs:
                continue
            self.deployments.observe(service, obs.get("image_id"), now)
            breaches = detect(service, obs, self.th)
            if breaches is None:
                continue
            self._update_streaks(service, breaches)

            incident = self._active.get(service)
            if incident:
                self._clean[service] = 0 if breaches else self._clean.get(service, 0) + 1
                if self._clean[service] >= self.th.recovery_clean_polls:
                    self._close(incident, now)
                continue                                   # one active incident per service

            alert_type = self._confirmed(service, breaches)
            if alert_type is None or now < self._cooldown_until.get(service, now):
                continue

            parent = self._attribution_parent(service, obs)
            if parent:
                if service not in parent["attached"]:
                    parent["attached"].append(service)
                    alerts.append(self._alert(service, alert_type, breaches[alert_type], obs, now,
                                              incident_id=parent["incident_id"],
                                              related=parent["incident_id"]))
                continue

            incident = {"incident_id": self._new_id(), "service": service, "alert_type": alert_type.value,
                        "opened_at": iso(now), "attached": []}
            self._active[service] = incident
            self._clean[service] = 0
            alerts.append(self._alert(service, alert_type, breaches[alert_type], obs, now,
                                      incident_id=incident["incident_id"]))
        return alerts

    def active_incidents(self) -> list[dict]:
        return [{**i, "attached": list(i["attached"])} for i in self._active.values()]

    def close_incident(self, incident_id: str, now: datetime) -> bool:
        """Explicit close (e.g. after the Supervisor verified recovery)."""
        for incident in list(self._active.values()):
            if incident["incident_id"] == incident_id:
                self._close(incident, now)
                return True
        return False

    # -- internals ----------------------------------------------------
    def _update_streaks(self, service: str, breaches: dict) -> None:
        for t in AlertType:
            key = (service, t)
            self._streak[key] = self._streak.get(key, 0) + 1 if t in breaches else 0

    def _confirmed(self, service: str, breaches: dict) -> AlertType | None:
        for t in ALERT_PRIORITY:
            if t in breaches and self._streak.get((service, t), 0) >= self.th.required_polls[t]:
                return t
        return None

    def _attribution_parent(self, service: str, obs: dict) -> dict | None:
        """Attach only if: dependency has an active incident, the dependent's OWN container is
        still running, and the dependent's logs show errors about that dependency."""
        if obs.get("container_status") != "running" or not self.log_provider:
            return None
        for dep in DEPENDENCIES.get(service, ()):
            parent = self._active.get(dep)
            if parent and dependency_evidence(dep, self.log_provider(service)):
                return parent
        return None

    def _close(self, incident: dict, now: datetime) -> None:
        self._active.pop(incident["service"], None)
        self.closed.append({**incident, "closed_at": iso(now)})
        grace = now + timedelta(seconds=self.th.cooldown_seconds)
        for service in [incident["service"], *incident["attached"]]:
            self._cooldown_until[service] = grace
            for t in AlertType:
                self._streak[(service, t)] = 0

    def _alert(self, service, alert_type, measurements, obs, now, incident_id, related=None) -> dict:
        return {
            "incident_id": incident_id,
            "service": service,
            "alert_type": alert_type.value,
            "severity": SEVERITY[alert_type],
            "description": DESCRIPTIONS[alert_type],
            "observed_measurements": dict(measurements),
            "recent_deployment": self.deployments.recent_deployment(service, obs.get("created_at"), now),
            "related_to_incident_id": related,
            "timestamp": iso(now),
        }
