"""Live demonstration: Monitor -> Supervisor, on a separate demo database.

    python -m scripts.live_demo          (run from the project root)

It does not inject failures, approve anything, or write experiment results.
Approvals are decided by a person in the dashboard's Approval Center.
"""
from __future__ import annotations

import os
import threading
import time
import urllib.request
from pathlib import Path

# Set BEFORE project imports, so the demo never writes into the evaluation database.
os.environ.setdefault("SENTINELOPS_DB_PATH", "data/demo/demo.db")

from experiments import wiring                      # noqa: E402  (also loads .env)
from monitor import health_checks                   # noqa: E402
from monitor.runner import Monitor                  # noqa: E402
from sentinel_database import get_incident          # noqa: E402
from supervisor.workflow import run_incident_workflow  # noqa: E402

STATE_FILE = Path("data/live-test/monitor_state.json")


def say(text: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {text}", flush=True)


def preflight() -> str | None:
    problem = wiring.monitoring_is_real() or wiring.images_are_known_good()
    if problem:
        return problem
    if not health_checks.check_all_services().get("all_healthy"):
        return "Not every service is healthy yet (docker compose ps)."
    url = os.environ.get("APPROVAL_SERVICE_URL") or "http://127.0.0.1:8001"
    try:
        urllib.request.urlopen(url.rstrip("/") + "/health", timeout=5).close()
    except OSError:
        return f"The approval service is not answering at {url}."
    return None


def show_progress(incident_id: str, done: threading.Event) -> None:
    last = None
    while not done.wait(1.0):
        status = (get_incident(incident_id) or {}).get("status")
        if status and status != last:
            last = status
            say(f"{incident_id[:8]}  status: {status}")
            if status == "PENDING_APPROVAL":
                say("Open the dashboard's Approval Center and decide (limit: 5 minutes).")


def handle(alert: dict) -> None:
    incident_id = alert["incident_id"]
    done = threading.Event()
    watcher = threading.Thread(target=show_progress, args=(incident_id, done), daemon=True)
    watcher.start()
    try:
        result = run_incident_workflow(alert, approach="agentic")
    except Exception as exc:
        say(f"{incident_id[:8]}  workflow crashed: {type(exc).__name__}")
        return
    finally:
        done.set()
        watcher.join()
    status = result.get("status")
    say(f"{incident_id[:8]}  FINISHED: {getattr(status, 'value', status)} {result.get('error_code') or ''}")


def on_alert(alert: dict) -> None:
    say(f"ALERT {alert['alert_type']} on {alert['service']}  (incident {alert['incident_id']})")
    threading.Thread(target=handle, args=(alert,), daemon=True).start()


def on_update(alert: dict) -> None:
    say(f"Related symptom on {alert['service']} attached to the existing incident.")


def main() -> int:
    problem = preflight()
    if problem:
        print("Not ready:", problem)
        return 2
    wiring.seed_deployment_state(STATE_FILE)
    monitor = Monitor(on_alert, on_update=on_update, state_file=str(STATE_FILE))
    say(f"Watching all services. Database: {os.environ['SENTINELOPS_DB_PATH']}. Ctrl+C to stop.")
    try:
        monitor.run()
    except KeyboardInterrupt:
        say("Stopped.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
