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


# ---------------------------------------------------------------- Member 4 records
class Color(Enum):
    RED = "red"


def fake_db(**functions):
    return types.SimpleNamespace(**functions)


def test_records_read_dict_incidents_and_approvals():
    when = datetime(2026, 12, 19, 10, 0, 7, tzinfo=timezone.utc)
    db = fake_db(
        get_incident=lambda i: {"diagnosis_completed_at": when, "root_cause": Color.RED, "proposed_action": "restart_container",
                                "retry_count": 1, "tool_call_count": 4},
        list_approvals=lambda i: [{"approval_id": "a1", "requested_at": when, "decided_at": None, "status": "PENDING"}],
        get_escalation_details=lambda i: None)
    facts = Member4Records(db).facts("i")
    assert facts["diagnosis_completed_timestamp"] == "2026-12-19T10:00:07.000Z"
    assert facts["root_cause_predicted"] == "red" and facts["retry_count"] == 1 and facts["tool_call_count"] == 4
    assert facts["approvals"] == [{"approval_id": "a1", "requested_at": "2026-12-19T10:00:07.000Z",
                                   "decided_at": None, "status": "PENDING"}]
    assert "escalated" not in facts and facts["notes"] == []


def test_records_read_object_incidents_and_nested_names():
    incident = types.SimpleNamespace(diagnosis=types.SimpleNamespace(root_cause="HIGH_CPU"), retries=0)
    facts = Member4Records(fake_db(get_incident=lambda i: incident)).facts("i")
    assert facts["root_cause_predicted"] == "HIGH_CPU" and facts["retry_count"] == 0     # 0 is a value, not missing
    assert "diagnosis_completed_timestamp" in facts["notes"][0]


def test_missing_fields_are_named_not_invented():
    facts = Member4Records(fake_db(get_incident=lambda i: {"root_cause": "HIGH_CPU"})).facts("i")
    assert "root_cause_predicted" in facts and "tool_call_count" not in facts
    assert "tool_call_count" in facts["notes"][0] and "retry_count" in facts["notes"][0]


def test_error_dict_and_absent_functions_are_treated_as_not_found():
    err = {"ok": False, "error_code": "NOT_FOUND", "message": "m"}
    facts = Member4Records(fake_db(get_incident=lambda i: err)).facts("i")
    assert facts["notes"] == ["incident record not found in the approach's database"] and facts["approvals"] == []
    assert Member4Records(fake_db()).facts("i")["approvals"] == []


def test_escalation_marks_the_incident_escalated():
    db = fake_db(get_incident=lambda i: {}, get_escalation_details=lambda i: {"escalated_at": "2026-12-19T10:01:00.000Z"})
    facts = Member4Records(db).facts("i")
    assert facts["escalated"] is True and facts["escalation_timestamp"] == "2026-12-19T10:01:00.000Z"


def test_records_report_a_missing_database_module():
    records = Member4Records()
    records.MODULE = "no_such_module_zz"
    with pytest.raises(ApproachUnavailable):
        records.facts("i")


# ---------------------------------------------------------------- workflow adapter
def test_workflow_runs_entry_on_a_thread_once_per_incident():
    gate, calls = threading.Event(), []

    def entry(alert):
        calls.append(alert["incident_id"])
        gate.wait(5)

    adapter = WorkflowAdapter("SentinelOps", entry)
    adapter.start_incident(ALERT)
    adapter.start_incident(ALERT)                                  # the same incident never starts twice
    assert wait_for(lambda: calls) and adapter.status(ALERT["incident_id"]) == "running" and adapter.busy()
    gate.set()
    assert wait_for(lambda: not adapter.busy())
    assert calls == [ALERT["incident_id"]] and adapter.status(ALERT["incident_id"]) == "finished"


def test_workflow_error_marks_failed_and_records_only_the_type():
    def entry(alert):
        raise RuntimeError("password=hunter2")
    adapter = WorkflowAdapter("Baseline", entry)
    adapter.start_incident(ALERT)
    assert wait_for(lambda: not adapter.busy())
    assert adapter.status(ALERT["incident_id"]) == "failed"
    notes = adapter.collect(ALERT["incident_id"])["notes"]
    assert notes == ["the approach stopped with an error (RuntimeError)"] and "hunter2" not in str(notes)


def test_workflow_escalated_status_comes_from_the_records():
    db = fake_db(get_incident=lambda i: {}, get_escalation_details=lambda i: {"escalated_at": "t"})
    adapter = WorkflowAdapter("SentinelOps", lambda a: None, Member4Records(db))
    adapter.start_incident(ALERT)
    assert wait_for(lambda: not adapter.busy())
    assert adapter.status(ALERT["incident_id"]) == "escalated"


def test_workflow_unknown_incident_is_failed_and_updates_start_nothing():
    calls = []
    adapter = WorkflowAdapter("SentinelOps", calls.append)
    assert adapter.status("nope") == "failed"
    adapter.note_update(ALERT)
    assert calls == []


def test_workflow_ignores_incidents_after_shutdown():
    calls = []
    adapter = WorkflowAdapter("SentinelOps", calls.append)
    adapter.shutdown()
    adapter.start_incident(ALERT)
    time.sleep(0.05)
    assert calls == []


def test_workflow_collect_survives_a_missing_database():
    records = Member4Records()
    records.MODULE = "no_such_module_zz"
    adapter = WorkflowAdapter("SentinelOps", lambda a: None, records)
    adapter.start_incident(ALERT)
    wait_for(lambda: not adapter.busy())
    assert adapter.collect(ALERT["incident_id"])["notes"] == ["no_such_module_zz is not importable"]
    assert adapter.status(ALERT["incident_id"]) == "finished"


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
    with pytest.raises(ApproachUnavailable):
        ap.build_adapter("Human")
