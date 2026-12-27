"""Live demonstration: Monitor -> Supervisor.

Run from the project root:

    python -m scripts.live_demo

Supports both the teacher demo and the main live demo
through environment variables.

It does not inject failures, approve anything, or write
experiment results.

Approvals are decided by a person in the dashboard's
Approval Center.
"""

from __future__ import annotations

import os
import threading
import time
import urllib.request
from pathlib import Path


# --------------------------------------------------
# DEMO CONFIGURATION
# --------------------------------------------------

# Set BEFORE project imports.
# Defaults to the teacher demo database.
os.environ.setdefault(
    "SENTINELOPS_DB_PATH",
    "data/demo/demo.db",
)

# Configurable monitor state file.
STATE_FILE = Path(
    os.environ.get(
        "MONITOR_STATE_FILE",
        "data/demo/monitor_state.json",
    )
)


# --------------------------------------------------
# PROJECT IMPORTS
# --------------------------------------------------

from experiments import wiring
from monitor import health_checks
from monitor.runner import Monitor
from sentinel_database import get_incident
from supervisor.workflow import run_incident_workflow


# --------------------------------------------------
# CONSOLE LOGGING
# --------------------------------------------------

def say(text: str) -> None:
    print(
        f"[{time.strftime('%H:%M:%S')}] {text}",
        flush=True,
    )


# --------------------------------------------------
# PREFLIGHT CHECKS
# --------------------------------------------------

def preflight() -> str | None:

    problem = (
        wiring.monitoring_is_real()
        or wiring.images_are_known_good()
    )

    if problem:
        return problem

    if not health_checks.check_all_services().get(
        "all_healthy"
    ):
        return (
            "Not every service is healthy yet "
            "(docker compose ps)."
        )

    url = (
        os.environ.get("APPROVAL_SERVICE_URL")
        or "http://127.0.0.1:8001"
    )

    try:
        urllib.request.urlopen(
            url.rstrip("/") + "/health",
            timeout=5,
        ).close()

    except OSError:
        return (
            f"The approval service is not "
            f"answering at {url}."
        )

    return None


# --------------------------------------------------
# INCIDENT PROGRESS
# --------------------------------------------------

def show_progress(
    incident_id: str,
    done: threading.Event,
) -> None:

    last = None

    while not done.wait(1.0):

        status = (
            get_incident(incident_id) or {}
        ).get("status")

        if status and status != last:

            last = status

            say(
                f"{incident_id[:8]}  "
                f"status: {status}"
            )

            if status == "PENDING_APPROVAL":
                say(
                    "Open the dashboard's Approval "
                    "Center and decide "
                    "(limit: 5 minutes)."
                )


# --------------------------------------------------
# SUPERVISOR WORKFLOW
# --------------------------------------------------

def handle(alert: dict) -> None:

    incident_id = alert["incident_id"]

    done = threading.Event()

    watcher = threading.Thread(
        target=show_progress,
        args=(incident_id, done),
        daemon=True,
    )

    watcher.start()

    try:

        result = run_incident_workflow(
            alert,
            approach="agentic",
        )

    except Exception as exc:

        say(
            f"{incident_id[:8]}  workflow crashed: "
            f"{type(exc).__name__}"
        )

        return

    finally:

        done.set()
        watcher.join()

    status = result.get("status")

    say(
        f"{incident_id[:8]}  FINISHED: "
        f"{getattr(status, 'value', status)} "
        f"{result.get('error_code') or ''}"
    )


# --------------------------------------------------
# MONITOR CALLBACKS
# --------------------------------------------------

def on_alert(alert: dict) -> None:

    say(
        f"ALERT {alert['alert_type']} "
        f"on {alert['service']}  "
        f"(incident {alert['incident_id']})"
    )

    threading.Thread(
        target=handle,
        args=(alert,),
        daemon=True,
    ).start()


def on_update(alert: dict) -> None:

    say(
        f"Related symptom on {alert['service']} "
        "attached to the existing incident."
    )


# --------------------------------------------------
# MAIN
# --------------------------------------------------

def main() -> int:

    problem = preflight()

    if problem:

        print("Not ready:", problem)
        return 2

    wiring.seed_deployment_state(STATE_FILE)

    monitor = Monitor(
        on_alert,
        on_update=on_update,
        state_file=str(STATE_FILE),
    )

    say("Live monitor started.")

    say(
        f"Database: "
        f"{os.environ['SENTINELOPS_DB_PATH']}"
    )

    say(f"Monitor state: {STATE_FILE}")

    say(
        "Approval API: "
        + (
            os.environ.get("APPROVAL_SERVICE_URL")
            or "http://127.0.0.1:8001"
        )
    )

    say("Watching all services. Ctrl+C to stop.")

    try:

        monitor.run()

    except KeyboardInterrupt:

        say("Stopped.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())