"""A stand-in Supervisor that exercises every Member 4 module in order.

    python -m scripts.demo_flow --offline                       scripted fake model
    python -m scripts.demo_flow --scenario worker               real Gemini, fake monitoring
    python -m scripts.demo_flow --scenario deployment --approver reject

It is NOT the real Supervisor (Member 1 owns that). It shows, and tests, the
order in which the real one is expected to call Member 4's functions:

    save_incident -> diagnose_incident (one extra try on UNKNOWN) -> propose_fix
    -> fixed policy -> save_approval -> decision -> consume_approval
    -> recovery log -> status update -> generate_incident_report

Uses a temporary database, so your real data/sentinelops.db is not touched.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from agents.diagnoser import diagnose_incident
from agents.remediator import propose_fix
from contracts.enums import RecoveryAction, ServiceName
from contracts.policy import get_action_policy
from llm.fake_client import FakeLLMClient
from llm.llm_client import LLMConfigError, create_llm_client
from reports.incident_report import generate_incident_report
from sentinel_database import (
    configure_database,
    consume_approval,
    save_approval,
    save_escalation,
    save_incident,
    save_recovery_log,
    timeout_approval_if_pending,
    update_incident_status,
)

MAX_RECOVERY_ATTEMPTS = 3


def default_executor(proposal: dict) -> tuple[dict, dict]:
    """Pretend the Executor succeeded and the health check confirmed recovery."""
    result = {"success": True, "message": f"{proposal['action']} executed on {proposal['target']}"}
    health = {"healthy": True, "recovered": True}
    return result, health


def run_flow(
    alert: dict,
    llm,
    monitoring: dict,
    approver: str = "approve",
    executor: Callable[[dict], tuple[dict, dict]] = default_executor,
) -> dict:
    """Run one incident. approver: approve | reject | timeout (scripted human)."""
    incident_id = alert["incident_id"]
    save_incident(alert)
    update_incident_status(incident_id, "INVESTIGATING")

    diagnoses: list[dict] = []
    proposals: list[dict] = []
    attempts: list[dict] = []
    outcomes: list[dict] = []
    history: list[dict] = []

    def escalate(reason: str, recommendation: str) -> dict:
        save_escalation({
            "incident_id": incident_id,
            "reason": reason,
            "diagnosis_attempts": diagnoses,
            "actions_proposed": proposals,
            "actions_attempted": attempts,
            "execution_outcomes": outcomes,
            "recommended_investigation": recommendation,
        })
        update_incident_status(incident_id, "ESCALATED")
        return finish("ESCALATED")

    def finish(status: str) -> dict:
        report = generate_incident_report(incident_id)
        return {"status": status, "incident_id": incident_id, "report": report["report"], "summary": report["summary"]}

    # -- diagnosis, with one extra investigation after UNKNOWN
    result = diagnose_incident(alert, llm=llm, monitoring=monitoring)
    if result["ok"] and result["diagnosis"]["root_cause"] == "UNKNOWN":
        diagnoses.append(result["diagnosis"])
        result = diagnose_incident(alert, previous_attempts=[result["diagnosis"]], llm=llm, monitoring=monitoring)
    if not result["ok"]:
        return escalate(result["error_code"], "The LLM could not complete the diagnosis; investigate manually.")
    diagnosis = result["diagnosis"]
    diagnoses.append(diagnosis)
    if diagnosis["root_cause"] == "UNKNOWN":
        return escalate("UNKNOWN_CAUSE", "Review the evidence gathered and inspect the services manually.")

    # -- remediation loop
    for _ in range(MAX_RECOVERY_ATTEMPTS):
        proposed = propose_fix(diagnosis, history, alert, llm=llm)
        if not proposed["ok"]:
            reason = "NO_SAFE_ALTERNATIVE" if proposed["error_code"] == "NO_SAFE_ALTERNATIVE" else proposed["error_code"]
            return escalate(reason, proposed["message"])
        proposal = proposed["proposal"]
        proposals.append(proposal)
        key = {k: proposal[k] for k in ("action", "target", "parameters")}

        policy = get_action_policy(RecoveryAction(proposal["action"]), ServiceName(proposal["target"]))
        if policy is None:
            history.append({**key, "outcome": "DENIED"})
            continue

        if policy["approval_required"]:
            update_incident_status(incident_id, "PENDING_APPROVAL")
            created = save_approval({"incident_id": incident_id, **key})
            approval_id = created["approval"]["approval_id"]
            if approver == "approve":
                save_approval({"approval_id": approval_id, "status": "APPROVED", "approver": "scripted-approver"})
            elif approver == "reject":
                save_approval({"approval_id": approval_id, "status": "REJECTED", "approver": "scripted-approver",
                               "decision_reason": "Rejected by the scripted approver"})
                history.append({**key, "outcome": "REJECTED"})
                continue
            else:
                if timeout_approval_if_pending(approval_id):
                    history.append({**key, "outcome": "TIMED_OUT"})
                    return escalate("APPROVAL_TIMEOUT", "No human decision was recorded; review the pending change.")
            if not consume_approval(approval_id, incident_id, proposal["action"], proposal["target"], proposal["parameters"]):
                return escalate("APPROVAL_NOT_CONSUMABLE", "The approval could not be consumed; do not execute.")

        update_incident_status(incident_id, "RECOVERING")
        attempts.append(key)
        execution, health = executor(proposal)
        outcomes.append({"execution": execution, "health": health})
        save_recovery_log(
            incident_id, proposal["action"], proposal["target"], proposal["parameters"],
            execution_result=execution, health_check_result=health,
        )
        if health.get("recovered"):
            update_incident_status(incident_id, "RESOLVED")
            return finish("RESOLVED")
        update_incident_status(incident_id, "FAILED")
        history.append({**key, "outcome": "FAILED"})

    return escalate("RETRY_LIMIT", "Recovery attempts did not restore the service.")


# --------------------------------------------------------------------------- demo data

def _alert(service: str, alert_type: str, description: str, measurements: dict, deployment: bool) -> dict:
    return {
        "incident_id": str(uuid.uuid4()), "service": service, "alert_type": alert_type, "severity": "high",
        "description": description, "observed_measurements": measurements,
        "recent_deployment": deployment, "timestamp": datetime.now(timezone.utc).isoformat(),
    }


def worker_scenario() -> tuple[dict, dict]:
    running = {"status": "running", "restart_count": 0}
    return (
        _alert("payment-worker", "SERVICE_DOWN", "Payment worker is not running", {"container_status": "exited"}, False),
        {
            "inspect_container": lambda s: {"service": s, **({"status": "exited", "exit_code": 137} if s == "payment-worker" else running)},
            "get_service_logs": lambda s: {"lines": ["worker received SIGKILL", "no processing activity"] if s == "payment-worker" else ["ok"]},
            "run_health_check": lambda s: {"healthy": s != "payment-worker"},
            "fetch_metrics": lambda s: {"cpu_percent": 0 if s == "payment-worker" else 5},
            "inspect_configuration": lambda key=None: {"keys": {}},
        },
    )


def deployment_scenario() -> tuple[dict, dict]:
    return (
        _alert("banking-api", "ERROR_RATE_HIGH", "Error rate on banking-api is far above normal",
               {"error_rate_percent": 62}, True),
        {
            "inspect_container": lambda s: {"service": s, "status": "running", "image_changed_minutes_ago": 12 if s == "banking-api" else None},
            "get_service_logs": lambda s: {"lines": ["ERROR: AttributeError in /accounts handler (new release)"] * 3 if s == "banking-api" else ["ok"]},
            "run_health_check": lambda s: {"healthy": s != "banking-api"},
            "fetch_metrics": lambda s: {"error_rate_percent": 62 if s == "banking-api" else 0.3},
            "inspect_configuration": lambda key=None: {"keys": {}},
        },
    )


def _offline_script(scenario: str) -> list:
    if scenario == "worker":
        return [
            {"action": "call_tool", "tool": "inspect_container", "arguments": {"service": "payment-worker"}},
            {"action": "final", "root_cause": "WORKER_STOPPED", "confidence": 0.95,
             "evidence": ["Container status is exited with exit code 137"]},
            {"action": "restart_container", "target": "payment-worker", "parameters": {},
             "reason": "The worker container is stopped", "advisory_risk": "low",
             "expected_side_effects": ["Temporary interruption of background processing"]},
        ]
    return [
        {"action": "call_tool", "tool": "get_service_logs", "arguments": {"service": "banking-api"}},
        {"action": "final", "root_cause": "BAD_DEPLOYMENT", "confidence": 0.9,
         "evidence": ["Errors began minutes after the image changed", "The same exception repeats in the logs"]},
        {"action": "rollback_deployment", "target": "banking-api", "parameters": {},
         "reason": "The new release is faulty", "advisory_risk": "high",
         "expected_side_effects": ["Brief API interruption during rollback"]},
        {"action": "restart_container", "target": "banking-api", "parameters": {},
         "reason": "A rollback was rejected; try a restart", "advisory_risk": "low",
         "expected_side_effects": ["Brief API interruption"]},
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--scenario", choices=("worker", "deployment"), default="worker")
    parser.add_argument("--approver", choices=("approve", "reject", "timeout"), default="approve")
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()

    alert, monitoring = worker_scenario() if args.scenario == "worker" else deployment_scenario()
    if args.offline:
        llm = FakeLLMClient(_offline_script(args.scenario))
        print(f"Mode: OFFLINE  scenario: {args.scenario}  approver: {args.approver}\n")
    else:
        try:
            llm = create_llm_client()
        except LLMConfigError as exc:
            print(f"Cannot start: {exc}")
            return 1
        print(f"Mode: LIVE ({llm.model})  scenario: {args.scenario}  approver: {args.approver}\n")

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        configure_database(f"sqlite:///{(Path(folder) / 'demo.db').as_posix()}")
        outcome = run_flow(alert, llm, monitoring, approver=args.approver)
        print(outcome["report"])
        print("FINAL STATUS:", outcome["status"])
        usage = llm.usage.snapshot()
        print(f"LLM requests: {usage['requests']}  prompt tokens: {usage['prompt_tokens']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
