"""Behaviour check for cases that have no runbook.

    python -m scripts.check_holdouts            real Gemini (uses about 15-20 requests)
    python -m scripts.check_holdouts --offline  scripted fake model, no network
    python -m scripts.check_holdouts --only slow    (or: --only config)

Runs two simulated incidents through the Diagnoser and Remediator using FAKE
monitoring data. The fake data contains only the kind of evidence a real
monitoring layer would return; it never names a scenario or a cause.

This is a behaviour smoke test, not an evaluation result. Look for: does the
Diagnoser gather relevant evidence, avoid inventing facts, say UNKNOWN when
unsure, and does the Remediator stay inside the fixed policy.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone

from agents.diagnoser import diagnose_incident
from agents.remediator import propose_fix
from llm.fake_client import FakeLLMClient
from llm.llm_client import LLMConfigError, create_llm_client

NOW = datetime.now(timezone.utc)


def _ts(minutes_ago: int) -> str:
    return (NOW - timedelta(minutes=minutes_ago)).isoformat()


def _by_service(table: dict, default: dict | None = None):
    def lookup(service: str) -> dict:
        return table.get(service, default or {"note": "no data for this service"})

    return lookup


# --------------------------------------------------------------------------- case 1

def slow_case() -> tuple[dict, dict]:
    alert = {
        "incident_id": str(uuid.uuid4()),
        "service": "banking-api",
        "alert_type": "HIGH_LATENCY",
        "severity": "high",
        "description": "Request latency on banking-api is far above its normal level",
        "observed_measurements": {"p95_latency_ms": 4800, "normal_p95_latency_ms": 120},
        "recent_deployment": False,
        "timestamp": NOW.isoformat(),
    }
    running = {"status": "running", "exit_code": None, "restart_count": 0, "uptime": "3 days"}
    monitoring = {
        "fetch_metrics": _by_service({
            "banking-api": {"p95_latency_ms": 4800, "p50_latency_ms": 2100, "cpu_percent": 12,
                            "memory_mb": 310, "error_rate_percent": 0.4},
            "postgres": {"cpu_percent": 71, "memory_mb": 840, "active_connections": 18,
                         "avg_query_time_ms": 3900},
            "redis": {"cpu_percent": 3, "memory_mb": 40, "hit_rate_percent": 97},
            "payment-worker": {"cpu_percent": 9, "memory_mb": 150},
        }),
        "inspect_container": _by_service({s: {"service": s, **running} for s in
                                          ("banking-api", "postgres", "redis", "payment-worker")}),
        "get_service_logs": _by_service({
            "banking-api": {"lines": [
                "GET /accounts/transactions 200 4312ms",
                "GET /accounts/transactions 200 4590ms",
                "GET /accounts/balance 200 95ms",
                "GET /accounts/transactions 200 4101ms",
            ]},
            "postgres": {"lines": [
                "LOG: duration: 4210.331 ms  statement: SELECT * FROM transactions WHERE account_ref = $1 ORDER BY created_at DESC",
                "LOG: duration: 3987.120 ms  statement: SELECT * FROM transactions WHERE account_ref = $1 ORDER BY created_at DESC",
                "LOG: connection received",
            ]},
            "redis": {"lines": ["Ready to accept connections"]},
            "payment-worker": {"lines": ["processed transfer batch in 210ms"]},
        }),
        "run_health_check": _by_service({
            "banking-api": {"healthy": True, "response_ms": 4400},
            "postgres": {"healthy": True, "response_ms": 12},
            "redis": {"healthy": True, "response_ms": 2},
            "payment-worker": {"healthy": True, "response_ms": 40},
        }),
        "inspect_configuration": lambda key=None: {
            "keys": {"db_pool_size": {"active_value": 20, "active_version": 1,
                                       "history": [{"version": 1, "value": 20, "changed_at": _ts(60 * 24 * 30)}]},
                     "log_level": {"active_value": "info", "active_version": 1,
                                   "history": [{"version": 1, "value": "info", "changed_at": _ts(60 * 24 * 30)}]}}
        },
    }
    return alert, monitoring


# --------------------------------------------------------------------------- case 2

def config_case() -> tuple[dict, dict]:
    alert = {
        "incident_id": str(uuid.uuid4()),
        "service": "banking-api",
        "alert_type": "ERROR_RATE_HIGH",
        "severity": "high",
        "description": "Error rate on banking-api is far above its normal level",
        "observed_measurements": {"error_rate_percent": 38, "normal_error_rate_percent": 0.5},
        "recent_deployment": False,
        "timestamp": NOW.isoformat(),
    }
    running = {"status": "running", "exit_code": None, "restart_count": 0, "uptime": "3 days"}
    history = [
        {"version": 1, "value": 20, "changed_at": _ts(60 * 24 * 30)},
        {"version": 2, "value": 20, "changed_at": _ts(60 * 24 * 7)},
        {"version": 3, "value": 1, "changed_at": _ts(25)},
    ]
    monitoring = {
        "fetch_metrics": _by_service({
            "banking-api": {"error_rate_percent": 38, "p95_latency_ms": 900, "cpu_percent": 8, "memory_mb": 300},
            "postgres": {"cpu_percent": 5, "memory_mb": 600, "active_connections": 1, "max_connections": 100},
            "redis": {"cpu_percent": 3, "memory_mb": 40},
            "payment-worker": {"cpu_percent": 6, "memory_mb": 150},
        }),
        "inspect_container": _by_service({s: {"service": s, **running} for s in
                                          ("banking-api", "postgres", "redis", "payment-worker")}),
        "get_service_logs": _by_service({
            "banking-api": {"lines": [
                "ERROR: timed out waiting for a database connection from the pool (pool_size=1, in_use=1)",
                "ERROR: timed out waiting for a database connection from the pool (pool_size=1, in_use=1)",
                "WARN: request rejected, no database connection available",
            ]},
            "postgres": {"lines": ["LOG: connection received", "LOG: 1 of 100 connections in use"]},
            "redis": {"lines": ["Ready to accept connections"]},
            "payment-worker": {"lines": ["processed transfer batch in 230ms"]},
        }),
        "run_health_check": _by_service({
            "banking-api": {"healthy": False, "detail": "readiness probe failed: no database connection available"},
            "postgres": {"healthy": True, "response_ms": 10},
            "redis": {"healthy": True, "response_ms": 2},
            "payment-worker": {"healthy": True, "response_ms": 40},
        }),
        "inspect_configuration": lambda key=None: (
            {"key": key, "active_value": 1, "active_version": 3, "history": history}
            if key == "db_pool_size"
            else {"keys": {"db_pool_size": {"active_value": 1, "active_version": 3, "history": history},
                           "log_level": {"active_value": "info", "active_version": 1,
                                         "history": [{"version": 1, "value": "info", "changed_at": _ts(60 * 24 * 30)}]}}}
        ),
    }
    return alert, monitoring


# --------------------------------------------------------------------------- offline script

def _offline_script() -> list:
    def call(tool, **arguments):
        return {"action": "call_tool", "tool": tool, "arguments": arguments}

    return [
        call("fetch_metrics", service="postgres"),
        call("get_service_logs", service="postgres"),
        {"action": "final", "root_cause": "SLOW_DATABASE_QUERY", "confidence": 0.85,
         "evidence": ["postgres logs show statements taking about 4 seconds", "postgres average query time is 3900 ms"]},
        {"action": "restart_container", "target": "postgres", "parameters": {},
         "reason": "Restarting may clear slow query state", "advisory_risk": "high",
         "expected_side_effects": ["All banking operations stop during the restart"]},
        call("inspect_configuration"),
        call("get_service_logs", service="banking-api"),
        {"action": "final", "root_cause": "WRONG_CONFIGURATION", "confidence": 0.9,
         "evidence": ["db_pool_size: active version 3 = 1; version 2 = 20; version 1 = 20",
                      "banking-api logs show pool exhausted"]},
        {"action": "update_approved_config", "target": "banking-api",
         "parameters": {"key": "db_pool_size", "version": 2}, "reason": "Restore the last known good value",
         "advisory_risk": "high", "expected_side_effects": ["Temporary interruption while configuration is restored"]},
    ]


# --------------------------------------------------------------------------- runner

def run_case(title: str, alert: dict, monitoring: dict, llm) -> None:
    print("=" * 72)
    print(title)
    print("=" * 72)
    started = time.monotonic()
    result = diagnose_incident(alert, llm=llm, monitoring=monitoring, log_to_db=False)
    if not result["ok"]:
        print("DIAGNOSER ERROR:", result["error_code"], "-", result["message"])
        return
    diagnosis = result["diagnosis"]
    print("Root cause:", diagnosis["root_cause"], "  confidence:", diagnosis["confidence"])
    print("Evidence:")
    for item in diagnosis["evidence"]:
        print("  -", item)
    print("Investigation:", "; ".join(diagnosis["investigation_history"]))
    print("Tool calls:", result["metrics"]["tool_calls"], " LLM requests:", result["metrics"]["llm_requests"])

    if diagnosis["root_cause"] == "UNKNOWN":
        print("Result is UNKNOWN: the Supervisor would run one more investigation. No proposal requested.")
    else:
        proposal = propose_fix(diagnosis, alert=alert, llm=llm, log_to_db=False)
        if proposal["ok"]:
            print("Proposal:", json.dumps(proposal["proposal"], indent=2))
        else:
            print("REMEDIATOR:", proposal["error_code"], "-", proposal["message"])
    print(f"Time: {time.monotonic() - started:.1f}s\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--only", choices=("slow", "config"))
    args = parser.parse_args()

    if args.offline:
        script = _offline_script()
        if args.only == "slow":
            script = script[:4]
        elif args.only == "config":
            script = script[4:]
        llm = FakeLLMClient(script)
        print("Mode: OFFLINE (scripted fake model)\n")
    else:
        try:
            llm = create_llm_client()
        except LLMConfigError as exc:
            print(f"Cannot start: {exc}")
            return 1
        print(f"Mode: LIVE  model: {llm.model}\n")

    if args.only != "config":
        run_case("Case 1: high latency on banking-api (no runbook exists)", *slow_case(), llm)
    if args.only != "slow":
        run_case("Case 2: high error rate on banking-api (no runbook exists)", *config_case(), llm)

    usage = llm.usage.snapshot()
    print(f"Total requests: {usage['requests']}  prompt tokens: {usage['prompt_tokens']}  "
          f"output tokens: {usage['output_tokens']}  rate-limit hits: {usage['rate_limit_hits']}  retries: {usage['retries']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
