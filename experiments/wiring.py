"""Connects the experiment loop to the real system (Member 3). Everything here needs Docker and the
other members' code, so it is kept thin and out of the unit tests; the logic lives in runner.py."""
from __future__ import annotations

import json
import os
from pathlib import Path

from chaos.injector import ChaosInjector
from chaos.scenarios import SCENARIOS
from experiments import frozen_config
from experiments.approaches import ApproachUnavailable, build_adapter
from experiments.experiment_logger import ExperimentLogger
from experiments.runner import ExperimentRunner, RunSettings
from experiments.scripted_approver import HttpApprovalPort, ScriptedApprover
from experiments.traffic import TrafficController
from monitor import api_probe, docker_reader, env, health_checks
from monitor.alerts import Thresholds
from monitor.runner import Monitor

APPROVAL_URL_ENV = "APPROVAL_SERVICE_URL"
APPROVER_DELAY = 5.0                       # seconds: the same fixed delay for every automated approval
MANUAL_TIMEOUT = 1800.0                    # a person needs longer than an automated approach
SERVICES_WITH_IMAGES = {"banking-api": "KNOWN_GOOD_API_TAG", "payment-worker": "KNOWN_GOOD_WORKER_TAG"}
EPOCH = "1970-01-01T00:00:00.000Z"


def images_are_known_good() -> str | None:
    """Preflight: a run must start from the known-good image of both deployable services."""
    for service, variable in SERVICES_WITH_IMAGES.items():
        info = docker_reader.get_container_info(service)
        wanted = env.get(variable, "1.0.0")
        if not info.get("image") or not str(info["image"]).endswith(f":{wanted}"):
            return f"{service} is not running the known-good image ({wanted}); redeploy it before starting."
    return None


def monitoring_is_real() -> str | None:
    """Preflight: in mock mode the Diagnoser and the recovery check see invented, healthy services."""
    from monitor.monitoring import is_real_mode

    if not is_real_mode():
        return "Set MONITOR_MODE=real in .env; the diagnostic tools are returning mock data."
    return None


def probe_user_can_log_in() -> str | None:
    """Preflight: the ordinary-user probe must be configured and must work on the healthy system.
    Without it the bad release, slow query and wrong configuration are invisible to the Monitor."""
    if not api_probe.configured():
        return "Set API_PROBE_USER and API_PROBE_PASSWORD (the fake demo user from `python -m banking.seed`)."
    result = api_probe.run_configured()
    if not result or not result["ok"]:
        return f"The demo user's login/read probe fails on the healthy system ({(result or {}).get('status')}); seed the banking database first."
    return None


def seed_deployment_state(path: Path) -> None:
    """Tell the Monitor's deployment tracker that the current (known-good) images are NOT new.
    Without this, a container recreated by the previous run's reset would look like a recent deployment."""
    state = {}
    for service in SERVICES_WITH_IMAGES:
        image_id = docker_reader.get_container_info(service).get("image_id")
        if image_id:
            state[service] = {"image_id": image_id, "changed_at": None, "first_seen": EPOCH}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2), encoding="utf-8")


def settings_for(approach: str, fingerprint: str | None = None) -> RunSettings:
    settings = RunSettings(fingerprint=fingerprint)
    if approach == "Manual":
        settings.run_timeout = MANUAL_TIMEOUT
    return settings


def frozen_config_for(approach: str) -> dict:
    config = frozen_config.current_config(Thresholds(), settings_for("SentinelOps"), APPROVER_DELAY, SCENARIOS)
    config["traffic"] = {"clients": int(env.get("TRAFFIC_CLIENTS", "10")),
                         "think_seconds": float(env.get("TRAFFIC_THINK_SECONDS", "1.0"))}
    # Member 1's workflow waits this long for an approval, then escalates: it shapes every automated run.
    config["supervisor"] = {"approval_timeout_seconds": float(env.get("APPROVAL_TIMEOUT_SECONDS", "300")),
                            "approval_poll_seconds": float(env.get("APPROVAL_POLL_SECONDS", "1"))}
    return config


def build_real_runner(approach: str, fingerprint: str | None = None, environ=os.environ) -> ExperimentRunner:
    adapter = build_adapter(approach, environ)
    approver_factory = None
    if approach != "Manual":
        url = environ.get(APPROVAL_URL_ENV)
        if not url:
            raise ApproachUnavailable(f"Set {APPROVAL_URL_ENV}=http://127.0.0.1:<port> (Member 1's approval service).")
        port = HttpApprovalPort(url)
        approver_factory = lambda belongs: ScriptedApprover(port, belongs, delay_seconds=APPROVER_DELAY)  # noqa: E731
    settings = settings_for(approach, fingerprint)

    def monitor_factory(on_alert, on_update, run_id):
        state = Path("data") / "runs" / run_id / "monitor_state.json"
        seed_deployment_state(state)
        return Monitor(on_alert, on_update=on_update, interval=settings.poll_interval,
                       state_file=str(state), thresholds=Thresholds())

    return ExperimentRunner(ChaosInjector(), monitor_factory, adapter, ExperimentLogger(),
                            health_checks.check_all_services, approver_factory, settings,
                            preflight_checks=[monitoring_is_real, images_are_known_good, probe_user_can_log_in],
                            traffic=TrafficController(Path("data") / "runs"))
