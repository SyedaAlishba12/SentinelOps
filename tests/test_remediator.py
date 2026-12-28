"""Tests for the Remediator (scripted LLM)."""

import json
import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agents.remediator import Remediator, propose_fix  # noqa: E402
from contracts.policy import ACTION_POLICY  # noqa: E402
from llm.fake_client import FakeLLMClient  # noqa: E402
from llm.llm_client import LLMConfigError, LLMProviderError  # noqa: E402
from sentinel_database import db  # noqa: E402
from sentinel_database import list_agent_logs, save_incident  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_db(tmp_path):
    db.configure_database(f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    yield


def make_diagnosis(root_cause="WORKER_STOPPED", **overrides) -> dict:
    diagnosis = {
        "incident_id": str(uuid.uuid4()),
        "root_cause": root_cause,
        "confidence": 0.95,
        "evidence": ["Container status is exited", "No recent worker processing activity"],
        "investigation_history": ["Checked container (payment-worker)"],
    }
    diagnosis.update(overrides)
    return diagnosis


def proposal(action="restart_container", target="payment-worker", parameters=None, risk="low", **extra):
    reply = {
        "action": action,
        "target": target,
        "parameters": parameters if parameters is not None else {},
        "reason": "Worker container is stopped",
        "advisory_risk": risk,
        "expected_side_effects": ["Temporary interruption of background processing"],
    }
    reply.update(extra)
    return reply


def run(script, diagnosis=None, history=None, alert=None):
    llm = FakeLLMClient(script)
    return Remediator(llm).propose(diagnosis or make_diagnosis(), history, alert), llm


# ---------------------------------------------------------------- happy path

def test_proposes_a_restart_for_a_stopped_worker():
    diagnosis = make_diagnosis()
    result, llm = run([proposal()], diagnosis)
    assert result["ok"]
    p = result["proposal"]
    assert p["incident_id"] == diagnosis["incident_id"]
    assert (p["action"], p["target"], p["parameters"]) == ("restart_container", "payment-worker", {})
    assert p["advisory_risk"] == "low"
    assert p["expected_side_effects"]
    assert result["metrics"]["llm_requests"] == 1
    assert llm.calls[-1]["messages"][-1]["role"] == "user"


def test_prompt_contains_the_fixed_policy_and_runbook_guidance():
    _, llm = run([proposal()])
    call = llm.calls[0]
    for (action, target) in ACTION_POLICY:
        assert f"{action.value} on {target.value}" in call["system"]
    assert "Runbook suggestion for WORKER_STOPPED" in call["messages"][0]["content"]


def test_holdout_causes_have_no_runbook_guidance():
    for cause in ("SLOW_DATABASE_QUERY", "WRONG_CONFIGURATION"):
        _, llm = run([proposal()], make_diagnosis(cause))
        assert f"There is no runbook for {cause}" in llm.calls[0]["messages"][0]["content"]


def test_advisory_risk_is_normalised_and_never_authoritative():
    result, _ = run([proposal(risk="LOW", target="postgres")])
    assert result["ok"]
    assert result["proposal"]["advisory_risk"] == "low"


def test_alert_context_is_optional_but_used_when_given():
    alert = {
        "incident_id": str(uuid.uuid4()),
        "service": "payment-worker",
        "alert_type": "SERVICE_DOWN",
        "severity": "high",
        "description": "Payment worker is not running",
        "observed_measurements": {},
        "timestamp": "2026-12-20T10:00:00+00:00",
    }
    _, llm = run([proposal()], alert=alert)
    assert "SERVICE_DOWN on payment-worker" in llm.calls[0]["messages"][0]["content"]


# ---------------------------------------------------------------- inputs

def test_unknown_diagnosis_never_reaches_the_llm():
    llm = FakeLLMClient([])
    result = Remediator(llm).propose(make_diagnosis("UNKNOWN"))
    assert result["error_code"] == "INVALID_INPUT"
    assert "UNKNOWN" in result["message"]
    assert llm.calls == []


def test_invalid_diagnosis_or_alert_is_rejected():
    llm = FakeLLMClient([])
    assert Remediator(llm).propose({"root_cause": "WORKER_STOPPED"})["error_code"] == "INVALID_INPUT"
    assert Remediator(llm).propose(make_diagnosis(), alert={"service": "x"})["error_code"] == "INVALID_INPUT"
    assert llm.calls == []


# ---------------------------------------------------------------- policy and parameter rules

def test_pairs_outside_the_policy_are_sent_back():
    result, llm = run([proposal("rollback_deployment", "redis", risk="high"), proposal()])
    assert result["ok"] and result["proposal"]["action"] == "restart_container"
    assert "not allowed by the fixed policy" in llm.calls[1]["messages"][-1]["content"]


def test_restart_and_rollback_must_use_empty_parameters():
    result, llm = run([proposal(parameters={"force": True}), proposal()])
    assert result["ok"] and result["proposal"]["parameters"] == {}
    assert "empty parameters" in llm.calls[1]["messages"][-1]["content"]


CONFIG_EVIDENCE = [
    "pool_size: active version 3 = 0; version 2 = 20; version 1 = 20",
    "banking-api logs show the connection pool is exhausted",
]


def config_diagnosis(evidence=None):
    return make_diagnosis("WRONG_CONFIGURATION", evidence=evidence or CONFIG_EVIDENCE)


def config_proposal(parameters):
    return proposal("update_approved_config", "banking-api", parameters, risk="high")


def test_valid_config_update_is_accepted():
    result, _ = run([config_proposal({"key": "pool_size", "version": 2})], config_diagnosis())
    assert result["ok"]
    assert result["proposal"]["action"] == "update_approved_config"
    assert result["proposal"]["target"] == "banking-api"
    assert result["proposal"]["parameters"] == {"key": "pool_size", "version": 2}


@pytest.mark.parametrize(
    "bad_parameters",
    [
        {"key": "pool_size", "version": "2"},
        {"key": "pool_size", "version": True},
        {"key": "pool_size", "version": 0},
        {"key": "pool_size", "version": 2, "x": 1},
        {"key": "", "version": 2},
        {"version": 2},
    ],
)
def test_invalid_config_parameters_are_sent_back(bad_parameters):
    result, llm = run(
        [config_proposal(bad_parameters), config_proposal({"key": "pool_size", "version": 2})],
        config_diagnosis(),
    )
    assert result["ok"] and result["proposal"]["parameters"] == {"key": "pool_size", "version": 2}
    assert "must be exactly" in llm.calls[1]["messages"][-1]["content"]


def test_config_update_is_only_allowed_on_banking_api():
    result, _ = run(
        [proposal("update_approved_config", "postgres", {"key": "k", "version": 1}, risk="high"), proposal()]
    )
    assert result["proposal"]["action"] == "restart_container"


def test_output_that_stays_invalid_returns_controlled_error():
    result, llm = run([{"action": "format_disk", "target": "redis"}] * 3)
    assert result["ok"] is False and result["error_code"] == "LLM_INVALID_OUTPUT"
    assert len(llm.calls) == 3


def test_missing_fields_are_sent_back():
    incomplete = {
        "action": "restart_container",
        "target": "payment-worker",
        "parameters": {},
        "reason": "stopped",
    }
    result, llm = run([incomplete, proposal()])
    assert result["ok"]
    assert "advisory_risk" in llm.calls[1]["messages"][-1]["content"]


# ---------------------------------------------------------------- history

def test_previous_failed_or_rejected_actions_are_not_repeated():
    history = [
        {"action": "restart_container", "target": "payment-worker", "parameters": {}, "outcome": "FAILED"},
        {"action": "rollback_deployment", "target": "payment-worker", "parameters": {}, "outcome": "REJECTED"},
    ]
    result, llm = run(
        [
            proposal(),
            proposal("rollback_deployment", "payment-worker", risk="high"),
            proposal("restart_container", "redis"),
        ],
        history=history,
    )
    assert result["proposal"]["target"] == "redis"
    assert "already attempted" in llm.calls[1]["messages"][-1]["content"]
    first = llm.calls[0]["messages"][0]["content"]
    assert "restart_container on payment-worker" in first and "FAILED" in first and "REJECTED" in first


def test_parameter_order_does_not_hide_a_repeat():
    history = [
        {
            "action": "update_approved_config",
            "target": "banking-api",
            "parameters": {"version": 2, "key": "pool_size"},
            "outcome": "FAILED",
        }
    ]
    diagnosis = config_diagnosis()
    repeat = config_proposal({"key": "pool_size", "version": 2})
    different = config_proposal({"key": "pool_size", "version": 1})
    result, _ = run([repeat, different], diagnosis, history)
    assert result["proposal"]["parameters"] == {"key": "pool_size", "version": 1}


def test_no_safe_alternative_is_reported_so_the_supervisor_can_escalate():
    history = [
        {"action": "restart_container", "target": "payment-worker", "parameters": {}, "outcome": "FAILED"}
    ]
    result, _ = run(
        [{"no_safe_alternative": True, "reason": "Only a restart is allowed and it already failed"}],
        history=history,
    )
    assert result["ok"] is False
    assert result["error_code"] == "NO_SAFE_ALTERNATIVE"
    assert "already failed" in result["message"]


# ---------------------------------------------------------------- failures and logging

def test_llm_failure_is_a_controlled_error():
    result, _ = run([LLMProviderError("rate_limited", "429")] * 4)
    assert result["error_code"] == "LLM_RATE_LIMITED"


def test_proposals_are_logged_for_the_incident_report():
    diagnosis = make_diagnosis()
    alert = {
        "incident_id": diagnosis["incident_id"],
        "service": "payment-worker",
        "alert_type": "SERVICE_DOWN",
        "severity": "high",
        "description": "Payment worker is not running",
        "observed_measurements": {},
        "timestamp": "2026-12-20T10:00:00+00:00",
    }
    assert save_incident(alert) is None
    result = propose_fix(diagnosis, llm=FakeLLMClient([proposal()]))
    assert result["ok"]
    log = list_agent_logs(diagnosis["incident_id"])[0]
    assert log["agent_name"] == "remediator"
    assert log["response"]["action"] == "restart_container"


def test_errors_are_logged_too_and_no_key_is_controlled(monkeypatch):
    diagnosis = make_diagnosis()
    save_incident({
        "incident_id": diagnosis["incident_id"],
        "service": "payment-worker",
        "alert_type": "SERVICE_DOWN",
        "severity": "high",
        "description": "d",
        "observed_measurements": {},
        "timestamp": "2026-12-20T10:00:00+00:00",
    })
    propose_fix(diagnosis, llm=FakeLLMClient([{"no_safe_alternative": True, "reason": "none"}]))
    assert list_agent_logs(diagnosis["incident_id"])[0]["response"]["error_code"] == "NO_SAFE_ALTERNATIVE"

    def no_key():
        raise LLMConfigError("GEMINI_API_KEY is not set.")

    monkeypatch.setattr("agents.remediator.create_llm_client", no_key)
    assert propose_fix(make_diagnosis(), log_to_db=False)["error_code"] == "LLM_NOT_CONFIGURED"


def test_the_remediator_never_touches_diagnostic_tools_or_the_executor():
    source = (Path(__file__).resolve().parents[1] / "agents" / "remediator.py").read_text(encoding="utf-8")
    for forbidden in ("executor", "diagnostic_tools", "DiagnosticToolbox", "docker"):
        assert forbidden not in source


# ---------------------------------------------------------------- config version must come from the evidence

def test_a_configuration_value_is_not_accepted_as_a_version_number():
    evidence = [
        "db_pool_size: active version 3 = 1; version 2 = 20; version 1 = 20",
        "pool exhausted",
    ]
    wrong = config_proposal({"key": "db_pool_size", "version": 20})
    right = config_proposal({"key": "db_pool_size", "version": 2})
    result, llm = run([wrong, right], config_diagnosis(evidence))
    assert result["ok"] and result["proposal"]["parameters"] == {"key": "db_pool_size", "version": 2}
    feedback = llm.calls[1]["messages"][-1]["content"]
    assert "Version 20 is not stated as a version number" in feedback
    assert "[1, 2, 3]" in feedback


def test_a_value_mentioned_without_the_word_version_does_not_count():
    evidence = ["db_pool_size is set to 1, down from 20", "connection pool exhausted"]
    result, llm = run(
        [
            config_proposal({"key": "db_pool_size", "version": 20}),
            {"no_safe_alternative": True, "reason": "No version stated"},
        ],
        config_diagnosis(evidence),
    )
    assert result["error_code"] == "NO_SAFE_ALTERNATIVE"
    assert "states no configuration version numbers" in llm.calls[1]["messages"][-1]["content"]


def test_a_key_that_is_not_in_the_evidence_is_refused():
    result, llm = run(
        [
            config_proposal({"key": "log_level", "version": 2}),
            config_proposal({"key": "pool_size", "version": 2}),
        ],
        config_diagnosis(),
    )
    assert result["proposal"]["parameters"]["key"] == "pool_size"
    assert "does not appear in the diagnosis evidence" in llm.calls[1]["messages"][-1]["content"]


@pytest.mark.parametrize(
    "evidence_text, expected",
    [
        ("version 2", {2}),
        ("Version: 3 = 1, version 2 = 20", {2, 3}),
        ("v2 and v3", {2, 3}),
        ("versions 1 and 2 held 20", {1, 2}),
        ("version=4", {4}),
        ("down from 20, now 1", set()),
        ("conversion 7", set()),
    ],
)
def test_versions_stated(evidence_text, expected):
    from agents.remediator import versions_stated

    assert versions_stated(evidence_text) == expected


def test_configuration_version_must_belong_to_the_requested_key():
    evidence = [
        "request_concurrency_limit: active version 2 = 1",
        "max_connection_pool: active version 3 = 20",
    ]

    wrong_version = config_proposal({
        "key": "request_concurrency_limit",
        "version": 3,
    })
    correct_version = config_proposal({
        "key": "request_concurrency_limit",
        "version": 2,
    })

    result, llm = run(
        [wrong_version, correct_version],
        config_diagnosis(evidence),
    )

    assert result["ok"]
    assert result["proposal"]["parameters"] == {
        "key": "request_concurrency_limit",
        "version": 2,
    }
    assert "not stated for configuration key" in llm.calls[1]["messages"][-1]["content"]


def test_configuration_version_must_be_associated_with_the_correct_key():
    evidence = [
        "request_concurrency_limit is active at version 2 with value 1.",
        "max_connection_pool is active at version 3 with value 20.",
    ]

    wrong = config_proposal({
        "key": "request_concurrency_limit",
        "version": 3,
    })
    correct = config_proposal({
        "key": "request_concurrency_limit",
        "version": 2,
    })

    result, llm = run(
        [wrong, correct],
        config_diagnosis(evidence),
    )

    assert result["ok"]
    assert result["proposal"]["parameters"] == {
        "key": "request_concurrency_limit",
        "version": 2,
    }
    assert "not stated for configuration key" in llm.calls[1]["messages"][-1]["content"]