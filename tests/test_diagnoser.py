"""Tests for the Diagnoser ReAct loop (scripted LLM, fake monitoring tools)."""

import json
import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agents import diagnostic_tools  # noqa: E402
from agents.diagnoser import Diagnoser, diagnose_incident  # noqa: E402
from llm.fake_client import FakeLLMClient  # noqa: E402
from llm.llm_client import LLMConfigError, LLMProviderError, trace_context  # noqa: E402
from sentinel_database import db  # noqa: E402
from sentinel_database import list_agent_logs, save_incident, search_past_incidents  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_db(tmp_path):
    db.configure_database(f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    yield


def make_alert(**overrides) -> dict:
    alert = {
        "incident_id": str(uuid.uuid4()),
        "service": "payment-worker",
        "alert_type": "SERVICE_DOWN",
        "severity": "high",
        "description": "Payment worker is not running",
        "observed_measurements": {"container_status": "exited"},
        "recent_deployment": False,
        "timestamp": "2026-12-20T10:00:00+00:00",
    }
    alert.update(overrides)
    return alert


def call_tool(tool, **arguments):
    return {"thought": "check", "action": "call_tool", "tool": tool, "arguments": arguments}


def final(root_cause="WORKER_STOPPED", confidence=0.95, evidence=None):
    return {
        "thought": "done",
        "action": "final",
        "root_cause": root_cause,
        "confidence": confidence,
        "evidence": evidence if evidence is not None else ["Container status is exited"],
    }


def fake_monitoring(**extra):
    tools = {
        "inspect_container": lambda service: {"service": service, "status": "exited", "exit_code": 137},
        "get_service_logs": lambda service: {"lines": ["worker stopped", "no processing activity"]},
        "run_health_check": lambda service: {"healthy": False},
        "fetch_metrics": lambda service: {"cpu": 2.0},
        "inspect_configuration": lambda key=None: {"settings": {"pool_size": 5}},
    }
    tools.update(extra)
    return tools


def run(script, alert=None, monitoring=None, previous=None, **kwargs):
    llm = FakeLLMClient(script)
    diagnoser = Diagnoser(llm, monitoring=monitoring or fake_monitoring(), **kwargs)
    return diagnoser.diagnose(alert or make_alert(), previous), llm


# ---------------------------------------------------------------- happy path

def test_investigates_and_returns_a_structured_diagnosis():
    alert = make_alert()
    result, llm = run(
        [
            call_tool("inspect_container", service="payment-worker"),
            call_tool("get_service_logs", service="payment-worker"),
            final(evidence=["Container status is exited", "No recent worker processing activity"]),
        ],
        alert,
    )
    assert result["ok"]
    diagnosis = result["diagnosis"]
    assert diagnosis["incident_id"] == alert["incident_id"]
    assert diagnosis["root_cause"] == "WORKER_STOPPED"
    assert diagnosis["confidence"] == 0.95
    assert diagnosis["evidence"] == ["Container status is exited", "No recent worker processing activity"]
    assert diagnosis["investigation_history"] == [
        "Checked container (payment-worker)",
        "Reviewed logs (payment-worker)",
    ]
    assert result["metrics"]["tool_calls"] == 2
    assert result["metrics"]["llm_requests"] == 3
    # The model saw the observed tool result.
    assert "exit_code" in llm.calls[1]["messages"][-1]["content"]
    # Every request ends with a user turn.
    assert all(c["messages"][-1]["role"] == "user" for c in llm.calls)


def test_unknown_when_evidence_is_insufficient():
    result, _ = run(
        [call_tool("run_health_check", service="payment-worker"), final("UNKNOWN", 0.2, [])]
    )
    assert result["ok"]
    assert result["diagnosis"]["root_cause"] == "UNKNOWN"
    assert result["diagnosis"]["evidence"]  # never empty


def test_service_name_variants_are_accepted():
    result, _ = run([call_tool("inspect_container", service="Payment_Worker"), final()])
    assert result["diagnosis"]["investigation_history"] == ["Checked container (Payment_Worker)"]


# ---------------------------------------------------------------- no ground truth

def test_only_schema_fields_reach_the_model():
    alert = make_alert(scenario="worker_stopped", expected_root_cause="WORKER_STOPPED", ground_truth={"x": 1})
    _, llm = run([call_tool("inspect_container", service="payment-worker"), final()], alert)
    sent = json.dumps(llm.calls[0])
    assert "scenario" not in sent and "ground_truth" not in sent
    assert "expected_root_cause" not in sent
    assert "WORKER_STOPPED" in sent  # the label list in the prompt is fine; only the alert fields are checked
    first_user_message = llm.calls[0]["messages"][0]["content"]
    assert "worker_stopped" not in first_user_message.lower()


# ---------------------------------------------------------------- safety

def test_only_approved_read_only_tools_can_run():
    def forbidden(*args, **kwargs):
        raise AssertionError("an action function must never be called")

    monitoring = fake_monitoring(restart_container=forbidden, docker_exec=forbidden)
    result, llm = run(
        [
            call_tool("restart_container", service="payment-worker"),
            call_tool("docker_exec", command="rm -rf /"),
            call_tool("inspect_container", service="payment-worker"),
            final(),
        ],
        monitoring=monitoring,
    )
    assert result["ok"]
    assert "not an approved read-only diagnostic tool" in llm.calls[1]["messages"][-1]["content"]
    assert result["diagnosis"]["investigation_history"][:2] == [
        "restart_container (payment-worker) [failed]",
        "docker_exec [failed]",
    ]


def test_secrets_in_tool_output_never_reach_the_llm():
    leaky = fake_monitoring(
        get_service_logs=lambda service: {
            "lines": ["connecting to postgres://admin:hunter2@db/bank", "password=topSecret77"],
            "config": {"db_password": "hunter2", "api_key": "AIzaSyA1234567890abcdefghijklmnopqrstuv"},
        }
    )
    _, llm = run([call_tool("get_service_logs", service="banking-api"), final("UNKNOWN", 0.1, [])], monitoring=leaky)
    sent = json.dumps(llm.calls)
    for secret in ("hunter2", "topSecret77", "AIzaSyA1234567890abcdefghijklmnopqrstuv"):
        assert secret not in sent


def test_instructions_inside_tool_output_are_marked_as_untrusted_data():
    _, llm = run([call_tool("get_service_logs", service="banking-api"), final("UNKNOWN", 0.1, [])])
    assert "untrusted data" in llm.calls[0]["system"]


def test_tool_exceptions_and_missing_monitoring_do_not_crash(monkeypatch):
    def boom(service):
        raise RuntimeError("docker socket password=abc12345 failed")

    monkeypatch.setattr(diagnostic_tools, "MONITORING_MODULE", "nonexistent.monitoring_module")
    result, llm = run(
        [
            call_tool("inspect_container", service="payment-worker"),
            call_tool("get_service_logs", service="payment-worker"),
            final("UNKNOWN", 0.1, []),
        ],
        monitoring={"inspect_container": boom},
    )
    assert result["ok"]
    observations = llm.calls[1]["messages"][-1]["content"] + llm.calls[2]["messages"][-1]["content"]
    assert "RuntimeError" in observations
    assert "abc12345" not in observations
    assert "not available yet" in observations


def test_bad_arguments_return_tool_errors():
    result, llm = run(
        [call_tool("inspect_container", service="mysql"), call_tool("search_runbook"), final("UNKNOWN", 0.1, [])]
    )
    assert result["ok"]
    assert "Unknown service" in llm.calls[1]["messages"][-1]["content"]
    assert "'query' is required" in llm.calls[2]["messages"][-1]["content"]


# ---------------------------------------------------------------- loop limits

def test_conclusion_without_evidence_is_pushed_back_once():
    result, llm = run(
        [final(), call_tool("inspect_container", service="payment-worker"), final()]
    )
    assert result["ok"] and result["diagnosis"]["root_cause"] == "WORKER_STOPPED"
    assert "not gathered any evidence" in llm.calls[1]["messages"][-1]["content"]


def test_repeated_conclusion_without_evidence_becomes_unknown():
    result, _ = run([final(), final()])
    assert result["diagnosis"]["root_cause"] == "UNKNOWN"
    assert result["diagnosis"]["confidence"] == 0.0


def test_tool_call_limit_forces_a_final_answer():
    result, llm = run(
        [
            call_tool("inspect_container", service="payment-worker"),
            call_tool("get_service_logs", service="payment-worker"),
            call_tool("run_health_check", service="payment-worker"),  # over the limit
            final("WORKER_STOPPED", 0.8, ["Container status is exited"]),
        ],
        max_tool_calls=2,
    )
    assert result["ok"] and result["metrics"]["tool_calls"] == 2
    assert "limit of 2 tool calls" in llm.calls[3]["messages"][-1]["content"]


def test_model_that_ignores_the_limit_gets_unknown():
    result, _ = run(
        [call_tool("inspect_container", service="payment-worker"),
         call_tool("get_service_logs", service="payment-worker"),
         call_tool("run_health_check", service="payment-worker"),
         call_tool("fetch_metrics", service="payment-worker")],
        max_tool_calls=2,
    )
    assert result["diagnosis"]["root_cause"] == "UNKNOWN"
    assert "limit" in result["diagnosis"]["evidence"][0]


def test_identical_repeated_call_is_refused_and_counted():
    result, llm = run(
        [call_tool("inspect_container", service="payment-worker"),
         call_tool("inspect_container", service="payment-worker"),
         final()],
    )
    assert result["metrics"]["tool_calls"] == 2
    assert "already made this exact call" in llm.calls[2]["messages"][-1]["content"]
    assert result["diagnosis"]["investigation_history"] == ["Checked container (payment-worker)"]


def test_investigation_timeout_is_a_controlled_llm_failure():
    now = [0.0]

    def slow_container(service):
        now[0] += 500.0
        return {"status": "exited"}

    llm = FakeLLMClient(
        [call_tool("inspect_container", service="payment-worker"), final()], clock=lambda: now[0]
    )
    diagnoser = Diagnoser(llm, monitoring=fake_monitoring(inspect_container=slow_container), timeout_seconds=60)
    result = diagnoser.diagnose(make_alert())
    assert result["ok"] is False and result["error_code"] == "LLM_TIMEOUT"


# ---------------------------------------------------------------- LLM failures

def test_persistent_rate_limit_returns_controlled_error():
    result, _ = run([LLMProviderError("rate_limited", "429")] * 4)
    assert result["ok"] is False and result["error_code"] == "LLM_RATE_LIMITED"


def test_persistently_invalid_output_returns_controlled_error():
    result, _ = run(["nonsense", "nonsense", "nonsense"])
    assert result["error_code"] == "LLM_INVALID_OUTPUT"


def test_invalid_root_cause_label_is_corrected_by_retry():
    bad = final("DISK_FULL")
    result, llm = run([bad, call_tool("inspect_container", service="payment-worker"), final()])
    assert result["ok"]
    assert "root_cause" in llm.calls[1]["messages"][-1]["content"]


def test_confidence_out_of_range_is_corrected_by_retry():
    result, _ = run([call_tool("inspect_container", service="payment-worker"), final(confidence=95), final(confidence=0.95)])
    assert result["ok"] and result["diagnosis"]["confidence"] == 0.95


def test_invalid_alert_is_rejected_before_any_llm_call():
    llm = FakeLLMClient([])
    result = Diagnoser(llm).diagnose({"service": "banking-api"})
    assert result["error_code"] == "INVALID_ALERT"
    assert llm.calls == []


# ---------------------------------------------------------------- retries and memory tools

def test_second_investigation_is_told_to_use_a_different_focus():
    previous = [{"root_cause": "UNKNOWN", "evidence": ["Health check failed"],
                 "investigation_history": ["Checked container (payment-worker)", "Reviewed logs (payment-worker)"]}]
    _, llm = run([call_tool("run_health_check", service="postgres"), final("UNKNOWN", 0.2, [])], previous=previous)
    first = llm.calls[0]["messages"][0]["content"]
    assert "DIFFERENT evidence focus" in first
    assert "Checked container (payment-worker)" in first


def test_runbook_tool_returns_symptom_matches_and_runs_no_action():
    result, llm = run(
        [call_tool("search_runbook", query="payment worker stopped pending transfers not processed"),
         call_tool("inspect_container", service="payment-worker"),
         final()]
    )
    observation = llm.calls[1]["messages"][-1]["content"]
    assert "worker_stopped" in observation
    assert result["ok"]


def test_past_incident_tool_excludes_the_current_incident():
    earlier = make_alert(timestamp="2026-12-01T10:00:00+00:00")
    current = make_alert()
    assert save_incident(earlier) is None and save_incident(current) is None
    _, llm = run(
        [call_tool("search_past_incidents", query="SERVICE_DOWN payment worker", service="payment-worker"),
         call_tool("inspect_container", service="payment-worker"),
         final()],
        current,
    )
    observation = llm.calls[1]["messages"][-1]["content"]
    assert earlier["incident_id"] in observation
    assert current["incident_id"] not in observation


# ---------------------------------------------------------------- entry point

def test_diagnose_incident_logs_to_the_database_for_later_retrieval():
    alert = make_alert()
    assert save_incident(alert) is None
    llm = FakeLLMClient([call_tool("inspect_container", service="payment-worker"), final()])
    result = diagnose_incident(alert, llm=llm, monitoring=fake_monitoring())
    assert result["ok"]
    logs = list_agent_logs(alert["incident_id"])
    assert logs[0]["agent_name"] == "diagnoser"
    assert logs[0]["response"]["root_cause"] == "WORKER_STOPPED"
    # Later incidents can now retrieve this diagnosis.
    past = search_past_incidents("SERVICE_DOWN payment worker", "payment-worker")
    assert past["results"][0]["diagnoses"][0]["root_cause"] == "WORKER_STOPPED"


def test_diagnose_incident_sets_trace_context_for_pydantic_alert(monkeypatch):
    from contracts.schemas import Alert

    alert = Alert.model_validate(make_alert())
    observed = {}

    def fake_diagnose(self, supplied_alert, previous_attempts=None):
        observed["context"] = trace_context.get()
        return {"ok": True}

    monkeypatch.setattr(Diagnoser, "diagnose", fake_diagnose)

    result = diagnose_incident(
        alert,
        llm=FakeLLMClient([]),
        log_to_db=False,
    )

    assert result["ok"] is True
    assert observed["context"] == (str(alert.incident_id), "diagnoser")
    assert trace_context.get() == (None, None)


def test_diagnose_incident_logs_controlled_errors_too():
    alert = make_alert()
    save_incident(alert)
    llm = FakeLLMClient([LLMProviderError("auth", "bad key")])
    result = diagnose_incident(alert, llm=llm, monitoring=fake_monitoring())
    assert result["error_code"] == "LLM_AUTH_ERROR"
    assert list_agent_logs(alert["incident_id"])[0]["response"]["error_code"] == "LLM_AUTH_ERROR"


def test_diagnose_incident_without_api_key_is_a_controlled_error(monkeypatch):
    def no_key():
        raise LLMConfigError("GEMINI_API_KEY is not set.")

    monkeypatch.setattr("agents.diagnoser.create_llm_client", no_key)
    result = diagnose_incident(make_alert(), log_to_db=False)
    assert result["ok"] is False and result["error_code"] == "LLM_NOT_CONFIGURED"


def test_search_tools_accept_the_other_names_a_model_may_use_for_the_query():
    result, llm = run(
        [call_tool("search_runbook", keywords=["payment", "worker", "stopped"]),
         call_tool("search_past_incidents", symptoms="worker not running", service="payment-worker"),
         call_tool("inspect_container", service="payment-worker"),
         final()]
    )
    assert result["ok"]
    assert "worker_stopped" in llm.calls[1]["messages"][-1]["content"]
    assert '"ok": true' in llm.calls[2]["messages"][-1]["content"].lower()
    assert "[failed]" not in " ".join(result["diagnosis"]["investigation_history"])


def test_prompt_tells_the_model_to_stop_when_evidence_agrees():
    _, llm = run([call_tool("inspect_container", service="payment-worker"), final()])
    assert "two or more independent observations support the root cause" in llm.calls[0]["system"]
    assert "relevant evidence needed for safe remediation" in llm.calls[0]["system"]

def test_prompt_preserves_configuration_version_evidence():
    _, llm = run([call_tool("inspect_container", service="payment-worker"), final()])
    prompt = llm.calls[0]["system"]

    assert "inspect the relevant configuration key" in prompt
    assert "observed version numbers" in prompt
    assert "Never invent a configuration key" in prompt


def test_configuration_version_observation_reaches_final_diagnosis():
    configuration = {
        "key": "request_concurrency_limit",
        "changeable": True,
        "active_value": 1,
        "active_version": 2,
        "history": [
            {"version": 1, "value": 10, "source": "initial"},
            {"version": 2, "value": 1, "source": "chaos_injection"},
        ],
    }

    monitoring = fake_monitoring(
        inspect_configuration=lambda key=None: configuration
    )

    result, llm = run(
        [
            call_tool(
                "inspect_configuration",
                key="request_concurrency_limit",
            ),
            final(
                "WRONG_CONFIGURATION",
                0.95,
                [
                    "request_concurrency_limit is currently 1 at version 2",
                    "Version 1 had value 10; version 2 changed it to 1",
                ],
            ),
        ],
        alert=make_alert(
            service="banking-api",
            alert_type="HIGH_LATENCY",
            description="Banking API requests are delayed",
        ),
        monitoring=monitoring,
    )

    assert result["ok"] is True

    # The actual configuration observation reached the LLM.
    observation = llm.calls[1]["messages"][-1]["content"]

    assert "request_concurrency_limit" in observation
    assert '"active_version": 2' in observation
    assert '"version": 1' in observation
    assert '"value": 10' in observation

    # The final diagnosis retains the evidence returned by the LLM.
    evidence = result["diagnosis"]["evidence"]

    assert any("request_concurrency_limit" in item for item in evidence)
    assert any("version 2" in item for item in evidence)
    assert any("Version 1" in item for item in evidence)



def test_prompt_guides_efficient_service_and_dependency_tool_selection():
    _, llm = run([call_tool("inspect_container", service="payment-worker"), final()])
    prompt = llm.calls[0]["system"]

    assert "run_health_check(postgres)" in prompt
    assert "query_ms" in prompt
    assert "run_health_check(redis)" in prompt
    assert "roundtrip_ms" in prompt
    assert "fetch_metrics(postgres)" in prompt
    assert "fetch_metrics(redis)" in prompt
    assert "fetch_metrics(banking-api)" in prompt
    assert "Do not repeat a measurement" in prompt
    assert "get_service_logs" in prompt
    assert "inspect_configuration" in prompt
