import pytest

from experiments.experiment_logger import ExperimentLogger
from experiments.timeline import (Approval, Facts, RunInfo, approval_wait_seconds, build_row,
                                  build_undetected_row)

RUN = RunInfo("r1", ["S4"], "SentinelOps", "2026-12-21T10:00:00.000Z", "2026-12-21T10:05:00.000Z")


def facts(**kw):
    base = dict(incident_id="i-1", target="payment-worker", alert_type="SERVICE_DOWN",
                detection_timestamp="2026-12-21T10:00:12.000Z")
    return Facts(**{**base, **kw})


# ---------------------------------------------------------------- approval wait
def test_no_approvals_means_zero_wait():
    assert approval_wait_seconds([], RUN.ended_at) == (0.0, [])


def test_wait_is_decided_minus_requested():
    a = Approval("a1", "2026-12-21T10:01:00.000Z", "2026-12-21T10:01:05.500Z", "APPROVED")
    assert approval_wait_seconds([a], RUN.ended_at) == (5.5, [])


def test_several_requests_are_summed():
    a = Approval("a1", "2026-12-21T10:01:00.000Z", "2026-12-21T10:01:10.000Z", "REJECTED")
    b = Approval("a2", "2026-12-21T10:02:00.000Z", "2026-12-21T10:02:05.000Z", "APPROVED")
    assert approval_wait_seconds([a, b], RUN.ended_at)[0] == 15.0


def test_undecided_request_counts_until_the_run_ended_and_says_so():
    a = Approval("a1", "2026-12-21T10:04:00.000Z", None, "PENDING")
    wait, notes = approval_wait_seconds([a], RUN.ended_at)
    assert wait == 60.0 and "undecided" in notes[0]


def test_decision_before_request_counts_zero():
    a = Approval("a1", "2026-12-21T10:01:00.000Z", "2026-12-21T10:00:59.000Z", "APPROVED")
    wait, notes = approval_wait_seconds([a], RUN.ended_at)
    assert wait == 0.0 and "earlier" in notes[0]


def test_request_without_requested_at_is_not_counted():
    wait, notes = approval_wait_seconds([Approval("a1", None, None, None)], RUN.ended_at)
    assert wait == 0.0 and notes


# ---------------------------------------------------------------- rows
def test_row_has_exactly_the_logger_fields_and_nulls():
    row = build_row(RUN, facts())
    ExperimentLogger  # imported for the field list below
    from experiments.experiment_logger import FIELDS
    assert set(row) <= set(FIELDS)
    assert row["root_cause_actual"] is None                  # restricted: never set here
    assert row["recovery_success"] is False and row["escalated"] is False
    assert row["incident_ids"] == ["i-1"] and row["scenario_ids"] == ["S4"]
    assert row["notes"] is None                              # None, never an empty string
    for name in ("diagnosis_completed_timestamp", "escalation_timestamp", "approval_status", "retry_count"):
        assert row[name] is None


def test_recovery_success_follows_the_confirmed_timestamp():
    row = build_row(RUN, facts(recovery_confirmed_timestamp="2026-12-21T10:01:00.000Z"))
    assert row["recovery_success"] is True


def test_escalated_true_when_timestamp_only():
    assert build_row(RUN, facts(escalation_timestamp="2026-12-21T10:02:00.000Z"))["escalated"] is True


def test_approval_status_is_the_latest_request_and_older_ones_are_listed():
    approvals = [Approval("a2", "2026-12-21T10:02:00.000Z", "2026-12-21T10:02:05.000Z", "APPROVED"),
                 Approval("a1", "2026-12-21T10:01:00.000Z", "2026-12-21T10:01:10.000Z", "REJECTED")]
    row = build_row(RUN, facts(approvals=approvals))
    assert row["approval_status"] == "APPROVED" and "REJECTED, APPROVED" in row["notes"]
    assert row["approval_wait_time"] == 15.0


def test_notes_are_joined_and_deduplicated():
    row = build_row(RUN, facts(notes=["a", "b"]), ["b", "c"])
    assert row["notes"] == "a; b; c"


def test_full_row_goes_through_the_logger_with_correct_durations(tmp_path):
    logger = ExperimentLogger(tmp_path / "r.csv")
    approvals = [Approval("a1", "2026-12-21T10:00:30.000Z", "2026-12-21T10:00:40.000Z", "APPROVED")]
    row = build_row(RUN, facts(diagnosis_completed_timestamp="2026-12-21T10:00:20.000Z",
                               recovery_confirmed_timestamp="2026-12-21T10:01:00.000Z", approvals=approvals,
                               root_cause_predicted="WORKER_STOPPED", action_executed="restart_container"))
    logger.append_row(row)
    saved = logger.read_rows()[0]
    assert saved["detection_time"] == 12.0 and saved["diagnosis_time"] == 8.0
    assert saved["total_recovery_time"] == 60.0 and saved["approval_wait_time"] == 10.0
    assert saved["recovery_time_excl_approval"] == 50.0
    assert saved["root_cause_actual"] is None


def test_undetected_row_is_valid_and_all_nulls_where_unknown(tmp_path):
    row = build_undetected_row(RUN, "payment-worker", "no incident was detected")
    assert row["incident_ids"] is None and row["approval_wait_time"] is None
    assert row["recovery_success"] is False and row["target"] == "payment-worker"
    logger = ExperimentLogger(tmp_path / "r.csv")
    logger.append_row(row)
    saved = logger.read_rows()[0]
    assert saved["detection_time"] is None and saved["total_recovery_time"] is None
    assert "null" in (tmp_path / "r.csv").read_text()
