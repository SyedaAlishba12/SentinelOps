import csv

import pytest

from experiments.experiment_logger import (
    FIELDS, ExperimentLogger, ExperimentLogError, compute_durations, seconds_between,
)


def make_row(**over):
    row = {
        "run_id": "run-001",
        "scenario_ids": ["S4"],
        "approach": "SentinelOps",
        "incident_ids": ["inc-1"],
        "injection_timestamp": "2026-12-19T10:00:00.000Z",
        "detection_timestamp": "2026-12-19T10:00:05.000Z",
        "diagnosis_completed_timestamp": "2026-12-19T10:00:20.000Z",
        "recovery_confirmed_timestamp": "2026-12-19T10:00:40.000Z",
        "approval_wait_time": 10,
        "alert_type": "SERVICE_DOWN",
        "target": "payment-worker",
        "recovery_success": True,
        "escalated": False,
        "retry_count": 0,
    }
    row.update(over)
    return row


@pytest.fixture
def log(tmp_path):
    return ExperimentLogger(tmp_path / "results.csv")


def test_header_has_exact_fields(log):
    with open(log.path, newline="") as fh:
        assert next(csv.reader(fh)) == FIELDS
    assert len(FIELDS) == 26


def test_durations_are_calculated_from_timestamps(log):
    row = log.append_row(make_row())
    assert row["detection_time"] == 5.0
    assert row["diagnosis_time"] == 15.0
    assert row["total_recovery_time"] == 40.0
    assert row["recovery_time_excl_approval"] == 30.0


def test_unavailable_values_are_literal_null(log):
    log.append_row(make_row(recovery_confirmed_timestamp=None, diagnosis_completed_timestamp=None))
    raw = list(csv.DictReader(open(log.path, newline="")))[0]
    for f in ("escalation_timestamp", "diagnosis_time", "total_recovery_time",
              "recovery_time_excl_approval", "root_cause_actual", "approval_status"):
        assert raw[f] == "null"
    assert "" not in raw.values() and "N/A" not in raw.values()
    assert log.read_rows()[0]["total_recovery_time"] is None


def test_read_roundtrip_types(log):
    log.append_row(make_row())
    r = log.read_rows()[0]
    assert r["scenario_ids"] == ["S4"] and r["incident_ids"] == ["inc-1"]
    assert r["recovery_success"] is True and r["escalated"] is False
    assert r["retry_count"] == 0


def test_combined_run_one_row_per_incident_same_run_id(log):
    log.append_row(make_row(incident_ids=["a"], target="payment-worker", scenario_ids=["S3", "S4"]))
    log.append_row(make_row(incident_ids=["b"], target="redis", scenario_ids=["S3", "S4"]))
    rows = log.read_rows()
    assert len(rows) == 2 and {r["run_id"] for r in rows} == {"run-001"}
    assert rows[0]["scenario_ids"] == rows[1]["scenario_ids"]


@pytest.mark.parametrize("bad", [
    {"approach": "Human"}, {"scenario_ids": []}, {"run_id": ""},
    {"injection_timestamp": "2026-12-19T10:00:00+05:00"},
    {"injection_timestamp": "2026-12-19T10:00:00"},
    {"mystery_field": 1},
])
def test_invalid_rows_rejected(log, bad):
    with pytest.raises(ExperimentLogError):
        log.append_row(make_row(**bad))


def test_empty_string_and_na_rejected(log):
    for bad in ("", "N/A"):
        with pytest.raises(ExperimentLogError):
            log.append_row(make_row(notes=bad))


def test_ground_truth_written_after_run_and_never_overwritten(log):
    log.append_row(make_row())
    assert log.read_rows()[0]["root_cause_actual"] is None
    assert log.write_ground_truth("run-001", "WORKER_STOPPED") == 1
    assert log.read_rows()[0]["root_cause_actual"] == "WORKER_STOPPED"
    with pytest.raises(ExperimentLogError):
        log.write_ground_truth("run-001", "REDIS_UNAVAILABLE")
    assert log.read_rows()[0]["root_cause_actual"] == "WORKER_STOPPED"


def test_ground_truth_per_target_in_combined_run(log):
    log.append_row(make_row(incident_ids=["a"], target="payment-worker"))
    log.append_row(make_row(incident_ids=["b"], target="redis"))
    log.write_ground_truth("run-001", "WORKER_STOPPED", target="payment-worker")
    log.write_ground_truth("run-001", "REDIS_UNAVAILABLE", target="redis")
    got = {r["target"]: r["root_cause_actual"] for r in log.read_rows()}
    assert got == {"payment-worker": "WORKER_STOPPED", "redis": "REDIS_UNAVAILABLE"}


def test_seconds_between_handles_none():
    assert seconds_between(None, "2026-12-19T10:00:00Z") is None
    assert compute_durations({"approval_wait_time": None})["total_recovery_time"] is None
