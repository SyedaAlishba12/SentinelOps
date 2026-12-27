"""`python -m experiments check`: is everything the experiments need in place? (Member 3)

Each check returns None when it passes, or a short message saying what to fix. Messages never contain
secrets, and an unexpected error is reported by its type only.
"""
from __future__ import annotations

import os
import urllib.request
from collections.abc import Callable


def _approval_service_up() -> str | None:
    url = os.environ.get("APPROVAL_SERVICE_URL")
    if not url:
        return "Set APPROVAL_SERVICE_URL=http://127.0.0.1:8001 in .env, then start Member 1's approval API."
    if not (url.startswith("http://127.0.0.1:") or url.startswith("http://localhost:")):
        return "APPROVAL_SERVICE_URL must point to this machine."
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/health", timeout=3) as response:
            return None if response.status == 200 else f"The approval API answered {response.status}."
    except Exception:
        return "The approval API is not answering. Start it: python -m supervisor.run_approval_api"


def default_checks() -> list[tuple[str, Callable[[], str | None]]]:
    from chaos.injector import ChaosInjector
    from chaos.methods import ConfigFaults, FaultDeployer, HookController
    from experiments import frozen_config, wiring
    from experiments.approaches import (BASELINE_DEFAULTS, BASELINE_ENV, WORKFLOW_DEFAULTS, WORKFLOW_ENV,
                                        ApproachUnavailable, Member4Records, load_entry)
    from monitor import health_checks

    def containers():
        result = health_checks.check_all_services()
        bad = [n for n, r in (result.get("services") or {}).items() if not r.get("healthy")]
        return None if result.get("all_healthy") else f"Not healthy: {', '.join(bad) or 'unknown'}. Start the stack first."

    def bad_image():
        tag = os.environ.get("FAULTY_API_TAG", "1.1.0")
        if FaultDeployer().image_exists(tag):
            return None
        return f"Image sentinelops/banking-api:{tag} is missing. Run infrastructure/build_release_1_1_0.ps1."

    def hooks():
        HookController().preflight("memory_leak")

    def config():
        ConfigFaults().current_version("request_concurrency_limit")

    def database():
        Member4Records()._module()

    def entry(env_name, defaults):
        def check():
            try:
                load_entry(env_name, defaults)
            except ApproachUnavailable as exc:
                return str(exc)
        return check

    def idle_chaos():
        return "A chaos run is still active. Run: python -m chaos reset" if ChaosInjector().status().get("active") else None

    def frozen():
        diffs = frozen_config.differences(wiring.frozen_config_for("SentinelOps"))
        if diffs is None:
            return "NOTE: not frozen yet (fine before calibration; run `python -m experiments freeze` afterwards)."
        return "Settings changed since the freeze: " + "; ".join(diffs) if diffs else None

    return [("containers healthy", containers), ("known-good images running", wiring.images_are_known_good),
            ("bad image (1.1.0) built", bad_image), ("demo user login and reads work", wiring.probe_user_can_log_in),
            ("fault hooks reachable (Member 2)", hooks), ("configuration module works (Member 2)", config),
            ("Member 4 database module importable", database),
            ("SentinelOps workflow entry found (Member 1)", entry(WORKFLOW_ENV, WORKFLOW_DEFAULTS)),
            ("Baseline entry found (Member 1)", entry(BASELINE_ENV if os.environ.get(BASELINE_ENV) else WORKFLOW_ENV,
                                                      BASELINE_DEFAULTS)),
            ("approval API answering (Member 1)", _approval_service_up),
            ("no chaos run left active", idle_chaos), ("measurement settings frozen", frozen)]


def run_checks(checks, out=print) -> int:
    failed = 0
    for name, check in checks:
        try:
            problem = check()
        except Exception as exc:                       # type only: a message could hold a path or a secret
            problem = f"check could not run ({type(exc).__name__})"
        if problem and problem.startswith("NOTE:"):
            out(f"[NOTE] {name}\n       {problem[5:].strip()}")
        elif problem:
            failed += 1
            out(f"[FAIL] {name}\n       {problem}")
        else:
            out(f"[ OK ] {name}")
    out(f"\n{len(checks) - failed} of {len(checks)} checks passed.")
    return 1 if failed else 0
