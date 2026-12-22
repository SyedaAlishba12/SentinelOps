"""Freeze the measurement settings before experiments start (Member 3).

Alert thresholds, poll interval, scripted-approver delay and load strength must be the same for every
run of every approach, so they are written to experiments/frozen_config.json once and every `run`
checks that nothing has changed. Each results row's notes carry the short fingerprint (cfg=...), so any
row can be traced to the settings it was measured with.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from pathlib import Path

DEFAULT_PATH = Path("experiments") / "frozen_config.json"


def _plain(value):
    if isinstance(value, dict):
        return {getattr(k, "value", str(k)): _plain(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return getattr(value, "value", value)


def current_config(thresholds, settings, approver_delay: float, scenarios) -> dict:
    """Everything that influences a measurement and must not change between runs."""
    return _plain({
        "thresholds": asdict(thresholds),
        "poll_interval": settings.poll_interval,
        "warmup_polls": settings.warmup_polls,
        "run_timeout": settings.run_timeout,
        "settle_grace": settings.settle_grace,
        "approver_delay": approver_delay,
        "scenario_parameters": {s.scenario_id: s.params for s in scenarios.values()},
    })


def fingerprint(config: dict) -> str:
    return hashlib.sha256(json.dumps(config, sort_keys=True, default=str).encode()).hexdigest()[:12]


def freeze(config: dict, path: str | Path = DEFAULT_PATH) -> str:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"fingerprint": fingerprint(config), "config": config}, indent=2, sort_keys=True),
                    encoding="utf-8")
    return fingerprint(config)


def differences(config: dict, path: str | Path = DEFAULT_PATH) -> list[str] | None:
    """None if nothing was frozen yet; otherwise the list of settings that differ (empty = identical)."""
    path = Path(path)
    if not path.exists():
        return None
    frozen = json.loads(path.read_text(encoding="utf-8"))["config"]
    out = []

    def walk(a, b, prefix=""):
        if isinstance(a, dict) and isinstance(b, dict):
            for key in sorted(set(a) | set(b)):
                walk(a.get(key), b.get(key), f"{prefix}{key}.")
        elif a != b:
            out.append(f"{prefix.rstrip('.')}: frozen {a!r}, now {b!r}")

    walk(frozen, config)
    return out
