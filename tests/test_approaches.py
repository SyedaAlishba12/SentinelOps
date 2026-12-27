import threading
import time
import types
from datetime import datetime, timezone
from enum import Enum

import pytest

from experiments import approaches as ap
from experiments.approaches import ApproachUnavailable, ManualAdapter, Member4Records, WorkflowAdapter

ALERT = {"incident_id": "11111111-aaaa", "service": "banking-api", "alert_type": "SERVICE_DOWN",
         "severity": "critical", "description": "x", "observed_measurements": {}, "recent_deployment": None,
         "timestamp": "2026-12-19T10:00:00.000Z"}


def wait_for(cond, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


# ---------------------------------------------------------------- load_entry
def test_load_entry_uses_the_environment_variable():
    fn = ap.load_entry("X", (), {"X": "json:dumps"})
    assert fn.__name__ == "dumps"


def test_load_entry_falls_back_to_the_first_default_that_imports():
    fn = ap.load_entry("X", ("no_such_pkg_zz:f", "json:loads"), {})
    assert fn.__name__ == "loads"


def test_load_entry_refuses_when_nothing_is_found():
    with pytest.raises(ApproachUnavailable, match="X"):
        ap.load_entry("X", ("no_such_pkg_zz:f",), {})


@pytest.mark.parametrize("bad", ["json", "json:", "os.path; rm -rf /:x", "../x:y", "a b:c"])
def test_load_entry_rejects_malformed_specs(bad):
    with pytest.raises(ApproachUnavailable):
        ap.load_entry("X", (), {"X": bad})


def test_load_entry_never_runs_the_function():
    assert ap.load_entry("X", (), {"X": "os:system"}) is __import__("os").system


# ---------------------------------------------------------------- Member 4 records (fake db module)
class Color(Enum):
    RED = "red"


def fake_db(**functions):
    return types.SimpleNamespace(**functions)


WHEN = datetime(2026, 12, 19, 10, 0, 7, tzinfo=timezone.utc)


def diag(cause, history, ts="2026-12-19T10:00:07.000Z", metrics=None):
    response = {"incident_id": "i", "root_cause": cause, "confidence": 0.9, "evidence": [],
                "investigation_history": history}
    if metrics:
        response["metrics"] = metrics
    return {"agent_name": "diagnoser", "response": response, "timestamp": ts}


def prop(action, ts="2026-12-19T10:00:09.000Z"):
    return {"agent_name": "remediator", "response": {"action": action, "target": "payment-worker"}, "timestamp": ts}


def approval(i="a1", status="APPROVED", action="restart_container"):
    return types.SimpleNamespace(approval_id=i, requested_at=WHEN, decided_at=WHEN, status=status, action=action)


def test_facts_come_from_the_agent_logs():
    db = fake_db(get_incident=lambda i: {"status": "RESOLVED"},
                 list_agent_logs=lambda i: [diag("WORKER_STOPPED", ["Checked container", "Fetched logs"]),
                                            prop("restart_container")],
                 list_approvals=lambda i: [approval()], get_escalation_details=lambda i: None)
    facts = Member4Records(db).facts("i")
    assert facts["diagnosis_completed_timestamp"] == "2026-12-19T10:00:07.000Z"
    assert facts["root_cause_predicted"] == "WORKER_STOPPED" and facts["action_proposed"] == "restart_container"
    assert facts["tool_call_count"] == 2 and facts["retry_count"] == 0
    assert facts["approvals"] == [{"approval_id": "a1", "requested_at": "2026-12-19T10:00:07.000Z",
                                   "decided_at": "2026-12-19T10:00:07.000Z", "status": "APPROVED"}]
    assert "escalated" not in facts and facts["notes"] == []


def test_stored_metrics_win_over_the_history_length():
    db = fake_db(get_incident=lambda i: {}, list_agent_logs=lambda i: [diag("X", ["a"], metrics={"tool_calls": 5})])
    assert Member4Records(db).facts("i")["tool_call_count"] == 5


def test_second_investigation_and_extra_proposals_count_as_retries_and_the_last_ones_win():
    logs = [diag("UNKNOWN", ["a", "b"], ts="t1"), diag("HIGH_CPU", ["c"], ts="t2"),
            prop("restart_container"), prop("rollback_deployment")]
    db = fake_db(get_incident=lambda i: {}, list_agent_logs=lambda i: logs, list_approvals=lambda i: [])
    facts = Member4Records(db).facts("i")
    assert facts["root_cause_predicted"] == "HIGH_CPU" and facts["diagnosis_completed_timestamp"] == "t2"
    assert facts["action_proposed"] == "rollback_deployment"
    assert facts["tool_call_count"] == 3 and facts["retry_count"] == 2          # 1 extra diagnosis + 1 extra proposal


def test_baseline_has_no_diagnosis_and_takes_its_action_from_the_approval():
    db = fake_db(get_incident=lambda i: {"status": "RESOLVED"}, list_agent_logs=lambda i: [],
                 list_approvals=lambda i: [approval("a1", "REJECTED", "restart_container"),
                                           approval("a2", "APPROVED", "rollback_deployment")])
    facts = Member4Records(db).facts("i", expect_diagnosis=False)
    assert "root_cause_predicted" not in facts and "tool_call_count" not in facts
    assert facts["action_proposed"] == "rollback_deployment" and facts["retry_count"] == 1
    assert facts["notes"] == []


def test_missing_diagnosis_is_noted_for_the_agentic_approach_only():
    db = fake_db(get_incident=lambda i: {"status": "INVESTIGATING"}, list_agent_logs=lambda i: [])
    assert Member4Records(db).facts("i")["notes"] == ["no diagnosis was recorded by the approach"]
    assert Member4Records(db).facts("i", expect_diagnosis=False)["notes"] == []


def test_agent_errors_are_named_without_their_messages():
    logs = [{"agent_name": "diagnoser", "response": {"error_code": "LLM_TIMEOUT", "message": "key=abc"}, "timestamp": "t"}]
    db = fake_db(get_incident=lambda i: {}, list_agent_logs=lambda i: logs)
    notes = Member4Records(db).facts("i")["notes"]
    assert "agent error(s) recorded: LLM_TIMEOUT" in notes and "abc" not in str(notes)


def test_escalation_from_the_escalation_record_or_the_incident_status():
    db = fake_db(get_incident=lambda i: {}, get_escalation_details=lambda i: {"created_at": "2026-12-19T10:01:00.000Z"})
    facts = Member4Records(db).facts("i")
    assert facts["escalated"] is True and facts["escalation_timestamp"] == "2026-12-19T10:01:00.000Z"
    db = fake_db(get_incident=lambda i: {"status": "ESCALATED", "resolved_at": "2026-12-19T10:02:00.000Z"})
    facts = Member4Records(db).facts("i")
    assert facts["escalated"] is True and facts["escalation_timestamp"] == "2026-12-19T10:02:00.000Z"


def test_error_dict_and_absent_functions_are_treated_as_not_found():
    err = {"ok": False, "error_code": "NOT_FOUND", "message": "m"}
    facts = Member4Records(fake_db(get_incident=lambda i: err)).facts("i")
    assert facts["notes"] == ["incident record not found in the approach's database"] and facts["approvals"] == []
    assert Member4Records(fake_db()).facts("i")["approvals"] == []
    assert Member4Records(fake_db()).status("i") is None


def test_status_returns_the_plain_incident_status():
    assert Member4Records(fake_db(get_incident=lambda i: {"status": Color.RED})).status("i") == "red"


def test_records_report_a_missing_database_module():
    records = Member4Records()
    records.MODULE = "no_such_module_zz"
    with pytest.raises(ApproachUnavailable):
        records.facts("i")


# ---------------------------------------------------------------- Member 4's real database
def test_against_the_real_sentinel_database(tmp_path):
    pytest.importorskip("sqlalchemy")
    db = pytest.importorskip("sentinel_database.db")
    from contracts.enums import ApprovalDecision          # noqa: F401  (real contracts must be present)
    db.configure_database(f"sqlite:///{(tmp_path / 'x.db').as_posix()}")
    incident = "11111111-2222-3333-4444-555555555555"
    alert = {"incident_id": incident, "service": "payment-worker", "alert_type": "SERVICE_DOWN", "severity": "high",
             "description": "d", "observed_measurements": {}, "recent_deployment": None,
             "related_to_incident_id": None, "timestamp": "2026-12-19T10:00:00Z"}
    assert db.save_incident(alert) is None
    db.save_agent_log(incident, "diagnoser", {"incident_id": incident, "root_cause": "WORKER_STOPPED",
                      "confidence": 0.9, "evidence": ["e"], "investigation_history": ["Checked container"]},
                      timestamp="2026-12-19T10:00:07Z")
    db.save_agent_log(incident, "remediator", {"action": "restart_container", "target": "payment-worker"},
                      timestamp="2026-12-19T10:00:09Z")
    created = db.save_approval({"incident_id": incident, "action": "restart_container",
                                "target": "payment-worker", "parameters": {}})
    assert created["ok"]
    records = Member4Records()
    assert records.status(incident) == "DETECTED"
    facts = records.facts(incident)
    assert facts["root_cause_predicted"] == "WORKER_STOPPED" and facts["diagnosis_completed_timestamp"] == "2026-12-19T10:00:07.000Z"
    assert facts["action_proposed"] == "restart_container" and facts["tool_call_count"] == 1 and facts["retry_count"] == 0
    assert facts["approvals"][0]["status"] == "PENDING" and facts["approvals"][0]["decided_at"] is None
    db.update_incident_status(incident, "ESCALATED")
    db.save_escalation({"incident_id": incident, "reason": "retry limit"})
    facts = records.facts(incident)
    assert facts["escalated"] is True and facts["escalation_timestamp"].endswith("Z")
    assert records.status(incident) == "ESCALATED"


# ---------------------------------------------------------------- workflow adapter
def test_workflow_calls_the_supervisor_entry_with_the_approach_name():
    seen = []
    adapter = WorkflowAdapter("SentinelOps", lambda alert, approach: seen.append((alert, approach)), to_alert=lambda a: ("obj", a["incident_id"]))
    adapter.start_incident(ALERT)
    assert wait_for(lambda: seen) and seen == [(("obj", ALERT["incident_id"]), "agentic")]
    base = WorkflowAdapter("Baseline", lambda alert, approach: seen.append(approach), to_alert=lambda a: a)
    base.start_incident(ALERT)
    assert wait_for(lambda: len(seen) == 2) and seen[-1] == "baseline"


def test_workflow_runs_entry_on_a_thread_once_per_incident():
    gate, calls = threading.Event(), []

    def entry(alert, approach):
        calls.append(alert["incident_id"])
        gate.wait(5)

    adapter = WorkflowAdapter("SentinelOps", entry, to_alert=lambda a: a)
    adapter.start_incident(ALERT)
    adapter.start_incident(ALERT)                                  # the same incident never starts twice
    assert wait_for(lambda: calls) and adapter.status(ALERT["incident_id"]) == "running" and adapter.busy()
    gate.set()
    assert wait_for(lambda: not adapter.busy())
    assert calls == [ALERT["incident_id"]] and adapter.status(ALERT["incident_id"]) == "finished"


def test_workflow_error_marks_failed_and_records_only_the_type():
    def entry(alert, approach):
        raise RuntimeError("password=hunter2")
    adapter = WorkflowAdapter("Baseline", entry, to_alert=lambda a: a)
    adapter.start_incident(ALERT)
    assert wait_for(lambda: not adapter.busy())
    assert adapter.status(ALERT["incident_id"]) == "failed"
    notes = adapter.collect(ALERT["incident_id"])["notes"]
    assert notes == ["the approach stopped with an error (RuntimeError)"] and "hunter2" not in str(notes)

def test_returned_workflow_failure_is_marked_failed_and_reported():
    adapter = WorkflowAdapter(
        "Baseline",
        lambda a, approach: {
            "ok": False,
            "error_code": "INCIDENT_SAVE_FAILED",
        },
        to_alert=lambda a: a,
    )

    adapter.start_incident(ALERT)
    assert wait_for(lambda: not adapter.busy())

    assert adapter.status(ALERT["incident_id"]) == "failed"

    notes = adapter.collect(ALERT["incident_id"])["notes"]
    assert "workflow returned an error (INCIDENT_SAVE_FAILED)" in notes


def test_returned_failure_does_not_expose_error_message():
    adapter = WorkflowAdapter(
        "Baseline",
        lambda a, approach: {
            "ok": False,
            "error_code": "DATABASE_ERROR",
            "message": "password=secret-value",
        },
        to_alert=lambda a: a,
    )

    adapter.start_incident(ALERT)
    assert wait_for(lambda: not adapter.busy())

    notes = adapter.collect(ALERT["incident_id"])["notes"]
    assert "workflow returned an error (DATABASE_ERROR)" in notes
    assert "secret-value" not in str(notes)


def test_invalid_alert_object_is_a_failure_of_that_incident_only():
    def bad(alert):
        raise ValueError("secret detail")
    adapter = WorkflowAdapter("SentinelOps", lambda a, approach: None, to_alert=bad)
    adapter.start_incident(ALERT)
    assert wait_for(lambda: not adapter.busy())
    assert adapter.status(ALERT["incident_id"]) == "failed"


@pytest.mark.parametrize("stored, expected", [
    ("RESOLVED", "finished"), ("ESCALATED", "escalated"), ("FAILED", "failed"),
    ("PENDING_APPROVAL", "running"), ("INVESTIGATING", "running"), ("RECOVERING", "running"), ("DETECTED", "running")])
def test_status_after_the_function_returned_follows_the_stored_incident_status(stored, expected):
    db = fake_db(get_incident=lambda i: {"status": stored})
    adapter = WorkflowAdapter("SentinelOps", lambda a, approach: None, Member4Records(db), to_alert=lambda a: a)
    adapter.start_incident(ALERT)
    assert wait_for(lambda: not adapter.busy())
    assert adapter.status(ALERT["incident_id"]) == expected


def test_status_falls_back_to_the_returned_status_when_nothing_is_stored():
    adapter = WorkflowAdapter("SentinelOps", lambda a, approach: {"status": "ESCALATED"}, to_alert=lambda a: a)
    adapter.start_incident(ALERT)
    assert wait_for(lambda: not adapter.busy())
    assert adapter.status(ALERT["incident_id"]) == "escalated"


def test_workflow_unknown_incident_is_failed_and_updates_start_nothing():
    calls = []
    adapter = WorkflowAdapter("SentinelOps", lambda a, approach: calls.append(a))
    assert adapter.status("nope") == "failed"
    adapter.note_update(ALERT)
    assert calls == []


def test_workflow_ignores_incidents_after_shutdown():
    calls = []
    adapter = WorkflowAdapter("SentinelOps", lambda a, approach: calls.append(a), to_alert=lambda a: a)
    adapter.shutdown()
    adapter.start_incident(ALERT)
    time.sleep(0.05)
    assert calls == []


def test_workflow_adapter_can_start_a_new_incident_after_shutdown():
    calls = []
    adapter = WorkflowAdapter(
        "Baseline",
        lambda alert, approach: calls.append(alert["incident_id"]),
        to_alert=lambda alert: alert,
    )

    first = {**ALERT, "incident_id": "first-run"}
    second = {**ALERT, "incident_id": "second-run"}

    adapter.start_incident(first)
    assert wait_for(lambda: calls == ["first-run"])
    assert wait_for(lambda: not adapter.busy())

    adapter.shutdown()

    # A closed adapter must ignore new incidents.
    adapter.start_incident(second)
    time.sleep(0.05)
    assert calls == ["first-run"]

    # The next experiment run must reopen the adapter.
    adapter.begin_run()
    adapter.start_incident(second)

    assert wait_for(lambda: calls == ["first-run", "second-run"])
    assert wait_for(lambda: not adapter.busy())


def test_workflow_collect_survives_a_missing_database():
    records = Member4Records()
    records.MODULE = "no_such_module_zz"
    adapter = WorkflowAdapter("SentinelOps", lambda a, approach: None, records, to_alert=lambda a: a)
    adapter.start_incident(ALERT)
    wait_for(lambda: not adapter.busy())
    assert adapter.collect(ALERT["incident_id"])["notes"] == ["no_such_module_zz is not importable"]
    assert adapter.status(ALERT["incident_id"]) == "finished"


def test_collect_does_not_expect_a_diagnosis_from_the_baseline():
    db = fake_db(get_incident=lambda i: {"status": "RESOLVED"}, list_agent_logs=lambda i: [])
    for approach, notes in (("SentinelOps", ["no diagnosis was recorded by the approach"]), ("Baseline", [])):
        adapter = WorkflowAdapter(approach, lambda a, approach: None, Member4Records(db), to_alert=lambda a: a)
        assert adapter.collect("i")["notes"] == notes


# ---------------------------------------------------------------- manual adapter
class Console:
    def __init__(self, answers):
        self.answers, self.said, self.prompts = list(answers), [], []

    def say(self, text):
        self.said.append(text)

    def ask(self, prompt):
        self.prompts.append(prompt)
        while not self.answers:
            time.sleep(0.01)
        return self.answers.pop(0)


def manual(answers, **kw):
    return ManualAdapter(console=Console(answers), now=lambda: "2026-12-19T10:00:00.000Z", **kw)


def test_manual_records_what_the_operator_reports():
    m = manual(["worker_stopped", "restart_container", "done"])
    m.start_incident(ALERT)
    assert wait_for(lambda: m.status(ALERT["incident_id"]) == "finished")
    facts = m.collect(ALERT["incident_id"])
    assert facts["root_cause_predicted"] == "WORKER_STOPPED" and facts["action_proposed"] == "restart_container"
    assert facts["diagnosis_completed_timestamp"] == "2026-12-19T10:00:00.000Z"
    assert facts["notes"] == [] and "escalated" not in facts


def test_manual_retries_invalid_answers():
    m = manual(["banana", "HIGH_CPU", "reboot", "none", "later", "done"])
    m.start_incident(ALERT)
    assert wait_for(lambda: m.status(ALERT["incident_id"]) == "finished")
    facts = m.collect(ALERT["incident_id"])
    assert facts["root_cause_predicted"] == "HIGH_CPU" and facts["action_proposed"] is None


def test_manual_escalation_is_recorded():
    m = manual(["UNKNOWN", "none", "escalate"])
    m.start_incident(ALERT)
    assert wait_for(lambda: m.status(ALERT["incident_id"]) == "escalated")
    facts = m.collect(ALERT["incident_id"])
    assert facts["escalated"] is True and facts["escalation_timestamp"]


def test_manual_never_shows_the_operator_scenario_information():
    m = manual(["UNKNOWN", "none", "done"])
    m.start_incident(ALERT)
    assert wait_for(lambda: m.status(ALERT["incident_id"]) == "finished")
    text = "\n".join(m.console.said)
    assert "S1" not in text and "scenario" not in text.lower() and "banking-api" in text


def test_manual_shutdown_ends_a_waiting_session_and_notes_it():
    m = manual([])
    m.start_incident(ALERT)
    assert wait_for(lambda: m.console.prompts)
    m.shutdown()
    m.console.answers.append("whatever")                      # a late answer is ignored
    thread = m._threads[ALERT["incident_id"]]
    thread.join(2)
    assert not thread.is_alive() and m.status(ALERT["incident_id"]) == "running"
    assert "the operator had not finished" in m.collect(ALERT["incident_id"])["notes"][-1]
    assert m.busy() is False


def test_manual_includes_approvals_from_the_records():
    db = fake_db(list_approvals=lambda i: [{"approval_id": "a", "requested_at": "r", "decided_at": "d", "status": "APPROVED"}])
    m = manual(["UNKNOWN", "none", "done"], records=Member4Records(db))
    m.start_incident(ALERT)
    assert wait_for(lambda: m.status(ALERT["incident_id"]) == "finished")
    assert m.collect(ALERT["incident_id"])["approvals"][0]["status"] == "APPROVED"


def test_manual_unknown_incident():
    m = manual([])
    assert m.status("x") == "failed" and m.collect("x")["notes"] == ["no operator session"]


# ---------------------------------------------------------------- build_adapter
def test_build_adapter_choices(monkeypatch):
    assert isinstance(ap.build_adapter("Manual"), ManualAdapter)
    monkeypatch.setenv(ap.WORKFLOW_ENV, "json:dumps")
    monkeypatch.setenv(ap.BASELINE_ENV, "json:loads")
    assert ap.build_adapter("SentinelOps").approach == "SentinelOps"
    assert ap.build_adapter("Baseline").entry.__name__ == "loads"
    monkeypatch.delenv(ap.BASELINE_ENV)
    assert ap.build_adapter("Baseline").entry.__name__ == "dumps"          # same Supervisor entry, approach="baseline"
    with pytest.raises(ApproachUnavailable):
        ap.build_adapter("Human")


# ---------------------------------------------------------------- Member 1's real workflow behaviour
def test_what_the_workflow_returned_wins_over_a_stale_stored_status():
    db = fake_db(get_incident=lambda i: {"status": "INVESTIGATING"})          # the status update itself failed
    adapter = WorkflowAdapter("SentinelOps", lambda a, approach: {"ok": False, "status": "ESCALATED"},
                              Member4Records(db), to_alert=lambda a: a)
    adapter.start_incident(ALERT)
    assert wait_for(lambda: not adapter.busy())
    assert adapter.status(ALERT["incident_id"]) == "escalated"


def test_a_non_final_returned_status_falls_back_to_the_stored_one():
    db = fake_db(get_incident=lambda i: {"status": "RESOLVED"})
    adapter = WorkflowAdapter("SentinelOps", lambda a, approach: {"status": "RECOVERING"}, Member4Records(db),
                              to_alert=lambda a: a)
    adapter.start_incident(ALERT)
    assert wait_for(lambda: not adapter.busy())
    assert adapter.status(ALERT["incident_id"]) == "finished"


def test_escalation_without_a_stored_time_uses_the_moment_the_workflow_ended():
    db = fake_db(get_incident=lambda i: {"status": "ESCALATED", "resolved_at": None})
    adapter = WorkflowAdapter("SentinelOps", lambda a, approach: None, Member4Records(db), to_alert=lambda a: a)
    adapter.start_incident(ALERT)
    assert wait_for(lambda: not adapter.busy())
    facts = adapter.collect(ALERT["incident_id"])
    assert facts["escalated"] is True and facts["escalation_timestamp"].endswith("Z")


def test_escalation_is_recorded_even_when_only_the_returned_status_says_so():
    adapter = WorkflowAdapter("Baseline", lambda a, approach: {"status": "ESCALATED"}, to_alert=lambda a: a)
    adapter.start_incident(ALERT)
    assert wait_for(lambda: not adapter.busy())
    assert adapter.collect(ALERT["incident_id"])["escalated"] is True


def test_a_stored_escalation_time_is_kept():
    db = fake_db(get_incident=lambda i: {"status": "ESCALATED", "resolved_at": "2026-12-19T10:02:00+00:00"})
    adapter = WorkflowAdapter("SentinelOps", lambda a, approach: None, Member4Records(db), to_alert=lambda a: a)
    adapter.start_incident(ALERT)
    assert wait_for(lambda: not adapter.busy())
    assert adapter.collect(ALERT["incident_id"])["escalation_timestamp"] == "2026-12-19T10:02:00.000Z"
