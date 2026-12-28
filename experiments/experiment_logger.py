"""Common experiment log (Member 3) - experiments/results.csv.

One CSV, identical fields for Manual, Baseline and SentinelOps.

Conventions (from the project document):
  * Timestamps: ISO-8601 UTC. Durations: seconds, calculated from timestamps.
  * Missing / not applicable values are written as the literal text  null
    (never "N/A" and never an empty string).
  * One row per incident; a combined run has several rows sharing one run_id
    and the same scenario_ids list.
  * root_cause_actual is restricted ground truth. It is written only AFTER the
    run and the approach's diagnosis are complete (write_ground_truth) and can
    never be overwritten once set.
"""
from __future__ import annotations

import csv
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

FIELDS = [
    "run_id", "scenario_ids", "approach", "incident_ids",
    "injection_timestamp", "detection_timestamp", "detection_time",
    "diagnosis_completed_timestamp", "diagnosis_time",
    "escalation_timestamp", "recovery_confirmed_timestamp",
    "approval_wait_time", "total_recovery_time", "recovery_time_excl_approval",
    "alert_type", "root_cause_predicted", "root_cause_actual",
    "action_proposed", "action_executed", "target", "approval_status",
    "recovery_success", "escalated", "retry_count", "tool_call_count", "notes",
]

APPROACHES = {"Manual", "Baseline", "SentinelOps"}
NULL = "null"
LIST_FIELDS = {"scenario_ids", "incident_ids"}
BOOL_FIELDS = {"recovery_success", "escalated"}
NUMBER_FIELDS = {
    "detection_time", "diagnosis_time", "approval_wait_time",
    "total_recovery_time", "recovery_time_excl_approval",
    "retry_count", "tool_call_count",
}
TIMESTAMP_FIELDS = {
    "injection_timestamp", "detection_timestamp", "diagnosis_completed_timestamp",
    "escalation_timestamp", "recovery_confirmed_timestamp",
}
DEFAULT_PATH = Path(os.environ.get("SENTINELOPS_RESULTS_PATH", "experiments/results.csv"))

class ExperimentLogError(ValueError):
    pass


# ---------- time helpers ----------
def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _parse_ts(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None or dt.utcoffset().total_seconds() != 0:
        raise ExperimentLogError(f"Timestamp must be ISO-8601 UTC: {value!r}")
    return dt


def seconds_between(start: str | None, end: str | None) -> float | None:
    """Duration in seconds, or None if either timestamp is missing."""
    if start is None or end is None:
        return None
    return round((_parse_ts(end) - _parse_ts(start)).total_seconds(), 3)


def compute_durations(row: dict) -> dict:
    """Fill the four duration fields from their timestamps (returns a new dict).

    approval_wait_time stays as supplied. When it is null it is treated as 0
    when subtracting, so recovery_time_excl_approval = total_recovery_time.
    """
    r = dict(row)
    r["detection_time"] = seconds_between(r.get("injection_timestamp"), r.get("detection_timestamp"))
    r["diagnosis_time"] = seconds_between(r.get("detection_timestamp"), r.get("diagnosis_completed_timestamp"))
    r["total_recovery_time"] = seconds_between(r.get("injection_timestamp"), r.get("recovery_confirmed_timestamp"))
    total = r["total_recovery_time"]
    wait = r.get("approval_wait_time") or 0
    r["recovery_time_excl_approval"] = None if total is None else round(total - wait, 3)
    return r


# ---------- encoding ----------
def _encode(field: str, value) -> str:
    if value is None:
        return NULL
    if field in LIST_FIELDS:
        return json.dumps(list(value))
    if field in BOOL_FIELDS:
        return "true" if value else "false"
    if isinstance(value, str) and (value == "" or value.strip().upper() == "N/A"):
        raise ExperimentLogError(f"{field}: use None (null), not {value!r}")
    return str(value)


def _decode(field: str, text: str):
    if text == NULL:
        return None
    if field in LIST_FIELDS:
        return json.loads(text)
    if field in BOOL_FIELDS:
        return text == "true"
    if field in NUMBER_FIELDS:
        number = float(text)
        return int(number) if number.is_integer() and field.endswith("_count") else number
    return text


def _validate(row: dict) -> None:
    unknown = set(row) - set(FIELDS)
    if unknown:
        raise ExperimentLogError(f"Unknown field(s): {sorted(unknown)}")
    if not row.get("run_id"):
        raise ExperimentLogError("run_id is required")
    if row.get("approach") not in APPROACHES:
        raise ExperimentLogError(f"approach must be one of {sorted(APPROACHES)}")
    if not row.get("scenario_ids"):
        raise ExperimentLogError("scenario_ids must be a non-empty list")
    for f in TIMESTAMP_FIELDS:
        if row.get(f) is not None:
            _parse_ts(row[f])


# ---------- logger ----------
class ExperimentLogger:
    def __init__(self, path: str | os.PathLike = DEFAULT_PATH):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists() or self.path.stat().st_size == 0:
            self._write_all([])

    def _write_all(self, rows: list[dict]) -> None:
        """Atomic rewrite so a crash never leaves a half-written CSV."""
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=FIELDS)
                writer.writeheader()
                writer.writerows(rows)
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    def _read_raw(self) -> list[dict]:
        with open(self.path, newline="", encoding="utf-8") as fh:
            return list(csv.DictReader(fh))

    def read_rows(self) -> list[dict]:
        """All rows decoded (null -> None, lists/bools/numbers converted)."""
        return [{f: _decode(f, raw[f]) for f in FIELDS} for raw in self._read_raw()]

    def append_row(self, row: dict, auto_durations: bool = True) -> dict:
        """Validate and append one incident row. Missing fields are stored as null."""
        _validate(row)
        full = {f: row.get(f) for f in FIELDS}
        if auto_durations:
            full = compute_durations(full)
        encoded = {f: _encode(f, full[f]) for f in FIELDS}
        raw = self._read_raw()
        raw.append(encoded)
        self._write_all(raw)
        return full

    def write_ground_truth(self, run_id: str, root_cause_actual: str, target: str | None = None) -> int:
        """Write restricted ground truth AFTER the run and diagnosis are complete.

        Updates rows of run_id (only those with the given target, if supplied)
        whose root_cause_actual is still null. Never overwrites an existing value.
        Returns the number of rows updated.
        """
        raw = self._read_raw()
        updated = 0
        for row in raw:
            if row["run_id"] != run_id:
                continue
            if target is not None and row["target"] != target:
                continue
            if row["root_cause_actual"] != NULL:
                raise ExperimentLogError(
                    f"root_cause_actual already set for run {run_id}; it cannot be overwritten"
                )
            row["root_cause_actual"] = root_cause_actual
            updated += 1
        if updated:
            self._write_all(raw)
        return updated
