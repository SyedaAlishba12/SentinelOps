"""Calibration helpers (Member 3): measure the real system BEFORE the thresholds are frozen.

Nothing here is an experiment: no approach runs, nothing is written to results.csv, and the reports go
to data/calibration/ (not committed). Two checks:

  idle      the healthy system under the background traffic: how close do CPU, memory, latency and the
            error rate come to the alert thresholds? (false alarms would spoil every run)
  scenario  inject ONE scenario alone, watch what the Monitor reports and how fast, then reset.
            Use it to confirm that a fault is strong enough to be detected (memory leak size, CPU load).

Hold-out scenarios (S8, S9) are refused unless --include-holdout is given, because the project rules
forbid tuning on them before the baseline is frozen. If you do check them, only confirm that the
pipeline works; do not change thresholds or fault strength because of what you see.
"""
from __future__ import annotations

import json
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path

from chaos.scenarios import SCENARIOS

DEFAULT_DIR = Path("data") / "calibration"
WARN_FRACTION = 0.75           # warn when a healthy-system peak reaches 75 % of an alert threshold


class RecordingCollector:
    """Wraps the Monitor's collector and keeps every observation it returns."""

    def __init__(self, inner):
        self.inner, self.samples = inner, []

    def collect(self) -> dict:
        observation = self.inner.collect()
        self.samples.append(observation)
        return observation


def _stat(values):
    values = [v for v in values if isinstance(v, (int, float))]
    return {"mean": round(statistics.fmean(values), 1), "max": round(max(values), 1)} if values else None


def summarise(samples: list[dict]) -> dict:
    services: dict = {}
    for name in sorted({s for sample in samples for s in sample}):
        rows = [sample[name] for sample in samples if name in sample]
        entry = {"cpu_percent": _stat(r.get("cpu_percent") for r in rows),
                 "memory_percent": _stat(r.get("memory_percent") for r in rows),
                 "memory_mb": _stat(r.get("memory_mb") for r in rows),
                 "polls_not_running": sum(1 for r in rows if r.get("container_status") != "running"),
                 "polls_unhealthy": sum(1 for r in rows if (r.get("health") or {}).get("healthy") is False)}
        api = [r["api"] for r in rows if r.get("api")]
        if api:
            entry["latency_ms"] = _stat(a.get("latency_ms") for a in api)
            entry["error_rate"] = _stat(a.get("error_rate") for a in api)
        services[name] = entry
    return services


def idle_warnings(summary: dict, thresholds) -> list[str]:
    limits = [("cpu_percent", thresholds.cpu_percent, "CPU %"), ("memory_percent", thresholds.memory_percent, "memory %"),
              ("latency_ms", thresholds.latency_ms, "latency ms"), ("error_rate", thresholds.error_rate, "error rate")]
    out = []
    for service, entry in summary.items():
        if entry["polls_not_running"] or entry["polls_unhealthy"]:
            out.append(f"{service}: {entry['polls_not_running']} poll(s) not running, {entry['polls_unhealthy']} unhealthy"
                       " on a healthy system - fix this before measuring")
        for key, limit, label in limits:
            stat = entry.get(key)
            if stat and stat["max"] >= WARN_FRACTION * limit:
                out.append(f"{service}: peak {label} {stat['max']} is within {int((1 - WARN_FRACTION) * 100)}% of the "
                           f"alert threshold {limit}; false alarms are likely - lower the traffic or raise the limit")
    return out


def idle_check(collector: RecordingCollector, thresholds, polls: int = 24, interval: float = 5.0,
               sleep=time.sleep) -> dict:
    for i in range(polls):
        collector.collect()
        if i < polls - 1:
            sleep(interval)
    summary = summarise(collector.samples)
    return {"kind": "idle", "polls": polls, "interval": interval, "summary": summary,
            "warnings": idle_warnings(summary, thresholds)}


def scenario_check(injector, monitor, recorder: RecordingCollector, scenario_id: str, timeout: float = 300.0,
                   poll_interval: float = 5.0, after_alert_polls: int = 3, include_holdout: bool = False,
                   sleep=time.sleep, monotonic=time.monotonic) -> dict:
    if scenario_id not in SCENARIOS:
        raise ValueError(f"Unknown scenario: {scenario_id}")
    scenario = SCENARIOS[scenario_id]
    if scenario.scenario_set == "holdout" and not include_holdout:
        raise ValueError(f"{scenario_id} is a hold-out scenario: it must not be used for tuning. "
                         "Add --include-holdout only to confirm that the pipeline works.")
    if injector.status().get("active"):
        raise ValueError("A failure is already injected. Reset it first.")
    alerts: list[dict] = []
    monitor.on_alert = lambda a: alerts.append(a)
    monitor.on_update = lambda a: alerts.append(a)
    run_id = f"calibration-{scenario_id.lower()}-{datetime.now(timezone.utc).strftime('%H%M%S')}"
    result = injector.inject([scenario_id], run_id)
    if not result.get("ok"):
        raise ValueError(f"Injection refused ({result.get('error_code')}).")
    started, first_alert_at, polls_after = monotonic(), None, 0
    before = len(recorder.samples)
    timed_out = False
    try:
        while True:
            now_alerts = monitor.poll_once()
            elapsed = monotonic() - started
            for alert in now_alerts:
                alert["_elapsed"] = round(elapsed, 1)
            if alerts and first_alert_at is None:
                first_alert_at = elapsed
            if first_alert_at is not None:
                polls_after += 1
                if polls_after > after_alert_polls:
                    break
            if elapsed >= timeout:
                timed_out = True
                break
            sleep(poll_interval)
    finally:
        reset = injector.reset(run_id)
    expected = scenario.expected_symptom
    return {"kind": "scenario", "scenario_id": scenario_id, "run_id": run_id, "timed_out": timed_out,
            "alerts": [{"alert_type": str(a.get("alert_type")), "service": a.get("service"),
                        "seconds_after_injection": a.get("_elapsed")} for a in alerts],
            "expected_symptom_seen": any(str(a.get("alert_type")) in expected for a in alerts),
            "seconds_to_first_alert": None if first_alert_at is None else round(first_alert_at, 1),
            "peak": summarise(recorder.samples[before:]),
            "reset_ok": bool(reset.get("ok") and reset.get("reset"))}


def save_report(report: dict, directory: str | Path = DEFAULT_DIR) -> Path:
    path = Path(directory)
    path.mkdir(parents=True, exist_ok=True)
    name = report["kind"] + (f"-{report['scenario_id'].lower()}" if "scenario_id" in report else "")
    target = path / f"{name}-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}.json"
    target.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    return target
