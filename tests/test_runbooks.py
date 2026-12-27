"""Tests for the runbooks and search_runbook (Member 4)."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from contracts.enums import DiagnosticTool, RecoveryAction, RootCause, ServiceName  # noqa: E402
from contracts.policy import get_action_policy  # noqa: E402
from runbooks import load_runbooks, search_runbook  # noqa: E402

EXPECTED_IDS = {
    "api_unavailable",
    "database_unavailable",
    "redis_unavailable",
    "worker_stopped",
    "high_cpu_usage",
    "memory_leak",
    "bad_deployment",
}

REQUIRED_FIELDS = {
    "id", "title", "root_cause", "description", "alert_types", "services", "keywords",
    "possible_causes", "symptoms", "evidence_to_inspect", "suggested_recovery", "risk",
    "verification_steps",
}


def test_exactly_the_seven_known_runbooks_exist():
    assert {rb["id"] for rb in load_runbooks()} == EXPECTED_IDS
    files = {p.stem for p in (Path(__file__).resolve().parents[1] / "runbooks").glob("*.json")}
    assert files == EXPECTED_IDS


def test_no_runbooks_for_the_two_holdout_scenarios():
    root_causes = {rb["root_cause"] for rb in load_runbooks()}
    assert RootCause.SLOW_DATABASE_QUERY.value not in root_causes
    assert RootCause.WRONG_CONFIGURATION.value not in root_causes
    text = json.dumps(load_runbooks()).lower()
    for phrase in ("slow query", "slow database query", "wrong configuration", "misconfigur", "update_approved_config"):
        assert phrase not in text


@pytest.mark.parametrize("runbook", load_runbooks(), ids=lambda rb: rb["id"])
def test_runbook_structure_and_consistency_with_policy(runbook):
    assert REQUIRED_FIELDS <= set(runbook)
    assert runbook["root_cause"] in {c.value for c in RootCause}
    assert runbook["root_cause"] != RootCause.UNKNOWN.value

    for item in runbook["evidence_to_inspect"]:
        assert item["tool"] in {t.value for t in DiagnosticTool}

    recovery = runbook["suggested_recovery"]
    action = RecoveryAction(recovery["action"])
    for target in recovery["targets"]:
        policy = get_action_policy(action, ServiceName(target))
        assert policy is not None, f"{action} on {target} is not allowed by contracts/policy.py"
        assert runbook["risk"]["level"] == policy["risk"]
        assert runbook["risk"]["approval_required"] == policy["approval_required"]


@pytest.mark.parametrize(
    "query, expected_id",
    [
        ("payment worker stopped, pending transfers not processed, container exited", "worker_stopped"),
        ("SERVICE_DOWN banking-api connection refused 502 container exited", "api_unavailable"),
        ("postgres connection refused could not connect to server", "database_unavailable"),
        ("redis connection refused cache errors", "redis_unavailable"),
        ("high cpu usage sustained above threshold", "high_cpu_usage"),
        ("memory usage keeps increasing steadily", "memory_leak"),
        ("error rate high after new version, recent deployment, image changed", "bad_deployment"),
    ],
)
def test_search_finds_the_right_runbook_from_symptoms(query, expected_id):
    result = search_runbook(query)
    assert result["ok"]
    assert result["results"][0]["id"] == expected_id
    assert result["results"][0]["matched_terms"]


def test_search_results_are_ranked_and_limited():
    result = search_runbook("SERVICE_DOWN container exited connection refused", top_k=2)
    scores = [r["score"] for r in result["results"]]
    assert len(scores) <= 2
    assert scores == sorted(scores, reverse=True)


def test_vague_or_holdout_style_symptoms_do_not_return_a_runbook():
    # Loose word overlap alone must never be presented as a matching runbook.
    for query in (
        "HIGH_LATENCY banking-api latency above threshold",
        "something strange is happening",
        "unexpected behaviour after settings changed",
    ):
        assert search_runbook(query) == {"ok": True, "results": []}


def test_search_rejects_empty_query():
    for bad in ("", "   ", None, 5):
        result = search_runbook(bad)
        assert result["ok"] is False
        assert result["error_code"] == "INVALID_INPUT"


def test_loaded_runbooks_are_copies():
    first = load_runbooks()
    first[0]["title"] = "changed"
    assert load_runbooks()[0]["title"] != "changed"
