"""Smoke test for the LLM integration.

    python -m llm.check_gemini            uses your real GEMINI_API_KEY (from .env)
    python -m llm.check_gemini --offline  uses a scripted fake model, no network

It checks, in order:
  1. Structured JSON output from the model.
  2. A full Diagnoser investigation (tool-calling loop) on a simulated
     "worker stopped" alert, using fake monitoring data.
  3. A Remediator proposal for that diagnosis.
and prints the request and token counts, which you need to plan how many
evaluation runs the free tier allows. Per-model free-tier request and token
limits are shown in Google AI Studio (https://aistudio.google.com/rate-limit).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from datetime import datetime, timezone

from agents.diagnoser import diagnose_incident
from agents.remediator import propose_fix
from llm.fake_client import FakeLLMClient
from llm.llm_client import LLMConfigError, create_llm_client


def _fake_monitoring() -> dict:
    return {
        "inspect_container": lambda service: {"service": service, "status": "exited", "exit_code": 137},
        "get_service_logs": lambda service: {"lines": ["worker received SIGKILL", "no processing activity"]},
        "run_health_check": lambda service: {"service": service, "healthy": False, "detail": "container not running"},
        "fetch_metrics": lambda service: {"cpu_percent": 0.0, "memory_mb": 0},
        "inspect_configuration": lambda key=None: {"settings": {}},
    }


def _offline_script() -> list:
    return [
        {"status": "ok", "number": 7},
        {"action": "call_tool", "tool": "inspect_container", "arguments": {"service": "payment-worker"}},
        {"action": "final", "root_cause": "WORKER_STOPPED", "confidence": 0.95,
         "evidence": ["Container status is exited", "Health check reports the container is not running"]},
        {"action": "restart_container", "target": "payment-worker", "parameters": {},
         "reason": "The worker container is stopped", "advisory_risk": "low",
         "expected_side_effects": ["Temporary interruption of background processing"]},
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--offline", action="store_true", help="use a scripted fake model (no network)")
    args = parser.parse_args()

    if args.offline:
        llm = FakeLLMClient(_offline_script())
        print("Mode: OFFLINE (scripted fake model)")
    else:
        try:
            llm = create_llm_client()
        except LLMConfigError as exc:
            print(f"Cannot start: {exc}")
            print("Create a .env file in the project folder containing: GEMINI_API_KEY=your-key")
            return 1
        print(f"Mode: LIVE  model: {llm.model}")

    started = time.monotonic()

    print("\n[1/3] Structured JSON output ...")

    def check(data: dict) -> dict:
        if data.get("status") != "ok":
            raise ValueError('"status" must be "ok".')
        return data

    reply = llm.generate_json(
        "Reply with a single JSON object and nothing else.",
        [{"role": "user", "content": 'Return exactly {"status": "ok", "number": 7}.'}],
        validate=check,
    )
    if not reply["ok"]:
        print("FAILED:", reply["error_code"], "-", reply["message"])
        return 1
    print("OK:", json.dumps(reply["data"]))

    print("\n[2/3] Diagnoser investigation (fake monitoring data) ...")
    alert = {
        "incident_id": str(uuid.uuid4()),
        "service": "payment-worker",
        "alert_type": "SERVICE_DOWN",
        "severity": "high",
        "description": "Payment worker is not running",
        "observed_measurements": {"container_status": "exited"},
        "recent_deployment": False,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    diagnosis = diagnose_incident(alert, llm=llm, monitoring=_fake_monitoring(), log_to_db=False)
    if not diagnosis["ok"]:
        print("FAILED:", diagnosis["error_code"], "-", diagnosis["message"])
        return 1
    print(json.dumps(diagnosis["diagnosis"], indent=2))
    print("Tool calls:", diagnosis["metrics"]["tool_calls"])

    print("\n[3/3] Remediator proposal ...")
    if diagnosis["diagnosis"]["root_cause"] == "UNKNOWN":
        print("The model answered UNKNOWN, so no proposal is requested (this is allowed behaviour).")
    else:
        proposal = propose_fix(diagnosis["diagnosis"], llm=llm, log_to_db=False)
        if not proposal["ok"]:
            print("FAILED:", proposal["error_code"], "-", proposal["message"])
            return 1
        print(json.dumps(proposal["proposal"], indent=2))

    usage = llm.usage.snapshot()
    print("\nUsage for this check (record these for your evaluation planning):")
    print(f"  requests: {usage['requests']}  (successful {usage['successful_requests']})")
    print(f"  prompt tokens: {usage['prompt_tokens']}   output tokens: {usage['output_tokens']}")
    print(f"  rate-limit hits: {usage['rate_limit_hits']}   retries: {usage['retries']}")
    print(f"  time: {time.monotonic() - started:.1f}s")
    print("\nAll checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
