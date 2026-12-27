"""End-to-end flow through all Member 4 modules, driven by a stand-in Supervisor."""

import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llm.fake_client import FakeLLMClient  # noqa: E402
from llm.llm_client import LLMProviderError  # noqa: E402
from scripts.demo_flow import _offline_script, deployment_scenario, run_flow, worker_scenario  # noqa: E402
from sentinel_database import (  # noqa: E402
    configure_database,
    get_escalation_details,
    get_incident,
    list_agent_logs,
    list_approvals,
    list_recovery_logs,
    search_past_incidents,
)


@pytest.fixture(autouse=True)
def fresh_db(tmp_path):
    configure_database(f"sqlite:///{(tmp_path / 'flow.db').as_posix()}")
    yield


def call(tool, **arguments):
    return {"action": "call_tool", "tool": tool, "arguments": arguments}


def final(cause, confidence, evidence):
    return {"action": "final", "root_cause": cause, "confidence": confidence, "evidence": evidence}


def proposal(action, target, risk, effect="Brief interruption"):
    return {"action": action, "target": target, "parameters": {}, "reason": f"{action} fits the evidence",
            "advisory_risk": risk, "expected_side_effects": [effect]}


def test_low_risk_incident_is_resolved_without_approval():
    alert, monitoring = worker_scenario()
    llm = FakeLLMClient(_offline_script("worker"))
    outcome = run_flow(alert, llm, monitoring)

    assert outcome["status"] == "RESOLVED"
    incident_id = outcome["incident_id"]
    assert get_incident(incident_id)["status"] == "RESOLVED"
    assert get_incident(incident_id)["resolved_at"] is not None
    assert list_approvals(incident_id) == []
    recovery = list_recovery_logs(incident_id)
    assert recovery[0]["executed_action"] == "restart_container"
    assert recovery[0]["health_check_result"]["recovered"] is True
    assert [log["agent_name"] for log in list_agent_logs(incident_id)] == ["diagnoser", "remediator"]
    assert "Recovery was confirmed by deterministic health checks" in outcome["report"]
    assert outcome["summary"]["final_root_cause"] == "WORKER_STOPPED"


def test_high_risk_action_is_approved_consumed_once_and_resolved():
    alert, monitoring = deployment_scenario()
    llm = FakeLLMClient(_offline_script("deployment")[:3])
    outcome = run_flow(alert, llm, monitoring, approver="approve")

    assert outcome["status"] == "RESOLVED"
    approval = list_approvals(outcome["incident_id"])[0]
    assert approval.status.value == "APPROVED"
    assert approval.risk == "high"          # from the fixed policy, not the model
    assert approval.approver == "scripted-approver"
    assert approval.consumed_at is not None
    assert outcome["summary"]["approval_requests"] == 1
    assert outcome["summary"]["approval_wait_seconds"] is not None


def test_rejection_leads_to_a_different_proposal_that_succeeds():
    alert, monitoring = deployment_scenario()
    llm = FakeLLMClient(_offline_script("deployment"))
    outcome = run_flow(alert, llm, monitoring, approver="reject")

    assert outcome["status"] == "RESOLVED"
    approvals = list_approvals(outcome["incident_id"])
    assert [a.status.value for a in approvals] == ["REJECTED"]
    # The second Remediator call was told what had been rejected.
    last_prompt = llm.calls[-1]["messages"][0]["content"]
    assert "rollback_deployment on banking-api" in last_prompt and "REJECTED" in last_prompt
    recovery = list_recovery_logs(outcome["incident_id"])
    assert [r["executed_action"] for r in recovery] == ["restart_container"]
    assert "Rejected by the scripted approver" in outcome["report"]


def test_approval_timeout_escalates_and_never_executes():
    alert, monitoring = deployment_scenario()
    llm = FakeLLMClient(_offline_script("deployment")[:3])
    outcome = run_flow(alert, llm, monitoring, approver="timeout")

    assert outcome["status"] == "ESCALATED"
    incident_id = outcome["incident_id"]
    assert [a.status.value for a in list_approvals(incident_id)] == ["TIMED_OUT"]
    assert list_recovery_logs(incident_id) == []
    assert get_escalation_details(incident_id)["reason"] == "APPROVAL_TIMEOUT"
    assert "Escalated to a human (APPROVAL_TIMEOUT)" in outcome["report"]


def test_unknown_diagnosis_gets_one_extra_investigation_then_escalates():
    alert, monitoring = worker_scenario()
    llm = FakeLLMClient([
        call("run_health_check", service="payment-worker"),
        final("UNKNOWN", 0.2, []),
        call("fetch_metrics", service="redis"),
        final("UNKNOWN", 0.2, []),
    ])
    outcome = run_flow(alert, llm, monitoring)

    assert outcome["status"] == "ESCALATED"
    second_start = [c for c in llm.calls if "DIFFERENT evidence focus" in c["messages"][0]["content"]]
    assert second_start, "the second investigation must ask for a different focus"
    assert get_escalation_details(outcome["incident_id"])["reason"] == "UNKNOWN_CAUSE"
    assert outcome["summary"]["diagnosis_attempts"] == 2
    assert list_recovery_logs(outcome["incident_id"]) == []   # nothing executed on an unknown cause


def test_llm_failure_escalates_instead_of_inventing_a_diagnosis():
    alert, monitoring = worker_scenario()
    llm = FakeLLMClient([LLMProviderError("rate_limited", "429")] * 4)
    outcome = run_flow(alert, llm, monitoring)

    assert outcome["status"] == "ESCALATED"
    assert get_escalation_details(outcome["incident_id"])["reason"] == "LLM_RATE_LIMITED"
    assert list_recovery_logs(outcome["incident_id"]) == []


def test_no_safe_alternative_escalates():
    alert, monitoring = deployment_scenario()
    llm = FakeLLMClient([
        call("get_service_logs", service="banking-api"),
        final("BAD_DEPLOYMENT", 0.9, ["Errors began after the image changed"]),
        {"no_safe_alternative": True, "reason": "Nothing safe is allowed for this cause"},
    ])
    outcome = run_flow(alert, llm, monitoring)
    assert outcome["status"] == "ESCALATED"
    assert get_escalation_details(outcome["incident_id"])["reason"] == "NO_SAFE_ALTERNATIVE"


def test_failed_recovery_is_retried_with_a_different_action_then_resolves():
    alert, monitoring = worker_scenario()
    calls = {"n": 0}

    def flaky_executor(prop):
        calls["n"] += 1
        recovered = calls["n"] > 1
        return {"success": True}, {"healthy": recovered, "recovered": recovered}

    llm = FakeLLMClient([
        call("inspect_container", service="payment-worker"),
        final("WORKER_STOPPED", 0.9, ["Container status is exited"]),
        proposal("restart_container", "payment-worker", "low"),
        proposal("restart_container", "redis", "low"),   # must differ from the failed attempt
    ])
    outcome = run_flow(alert, llm, monitoring, executor=flaky_executor)

    assert outcome["status"] == "RESOLVED"
    recovery = list_recovery_logs(outcome["incident_id"])
    assert [r["health_check_result"]["recovered"] for r in recovery] == [False, True]
    assert "FAILED" in llm.calls[-1]["messages"][0]["content"]


def test_later_incidents_learn_from_earlier_ones():
    alert, monitoring = worker_scenario()
    run_flow(alert, FakeLLMClient(_offline_script("worker")), monitoring)

    past = search_past_incidents("SERVICE_DOWN payment worker not running", "payment-worker")
    assert past["results"][0]["diagnoses"][0]["root_cause"] == "WORKER_STOPPED"
    assert past["results"][0]["recovery_attempts"][0]["outcome"] == "worked"
    assert past["action_summary"]["restart_container:payment-worker"]["worked"] == 1

    # A new incident can find it, but never itself.
    new_alert = dict(alert, incident_id=str(uuid.uuid4()))
    run_flow(new_alert, FakeLLMClient([
        call("search_past_incidents", query="SERVICE_DOWN payment worker", service="payment-worker"),
        final("WORKER_STOPPED", 0.9, ["A past incident with the same symptoms was fixed by a restart"]),
        proposal("restart_container", "payment-worker", "low"),
    ]), monitoring)
    assert len(list_recovery_logs(new_alert["incident_id"])) == 1
