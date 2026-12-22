"""Chaos Injector (Member 3): controlled failure injection and reset.

Public interface (used by the experiment harness and the dashboard's Chaos Testing page):
    inject_failure(scenario_ids, run_id=None) -> dict
    reset_failure(run_id=None)               -> dict
    list_scenarios()                         -> dict   (ids + titles only)
    chaos_status()                           -> dict   (no scenario information)
Errors: {"ok": False, "error_code": "...", "message": "..."}.

Safety / data-separation rules enforced here:
  * Only the four known containers can be touched, and only stop/start - never remove,
    kill, exec, or delete volumes. `docker stop` is used (restart policy unless-stopped
    does NOT revive a manually stopped container; a kill/crash would self-heal).
  * No scenario name or expected root cause is ever sent to Docker, written to a container
    log, or returned by inject/reset/status. They go only to the restricted record.
  * Ground truth reaches results.csv ONLY via record_ground_truth(), and only after the run
    was reset (= finished). It is never overwritten.
  * Injection refuses to start from an unhealthy system (comparable starting states) and
    rolls back if a combined injection fails half-way.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from chaos.methods import (INJECTION_ORDER, ConfigFaults, FaultDeployer, LoadController, MethodError,
                           MethodRunner, combination_problem)
from chaos.scenarios import SCENARIOS
from experiments.experiment_logger import ExperimentLogError, ExperimentLogger
from monitor import docker_reader, health_checks
from monitor.alerts import ServiceName, parse_iso

DEFAULT_RESTRICTED_DIR = Path("data") / "restricted"
ALLOWED_CONTAINERS = frozenset(s.value for s in ServiceName)
IMPLEMENTED_METHODS = frozenset(INJECTION_ORDER)
API_QUIET_SECONDS = 600     # the wrong-configuration scenario needs an API image unchanged for 10+ minutes
_RUN_ID = re.compile(r"[A-Za-z0-9_.-]{1,64}")


class ChaosError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def _err(code: str, message: str) -> dict:
    return {"ok": False, "error_code": code, "message": message}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


# ---------------------------------------------------------------- Docker (stop/start only)
class DockerController:
    """The ONLY Docker access of the injector: stop, start, status of the four containers."""

    def __init__(self, stop_timeout: int = 3):
        self.stop_timeout = stop_timeout

    def _container(self, name: str):
        if name not in ALLOWED_CONTAINERS:
            raise ChaosError("INVALID_TARGET", f"Not an injectable service: {name!r}")
        import docker

        return docker.from_env(timeout=30).containers.get(name)

    def stop(self, name: str) -> None:
        self._container(name).stop(timeout=self.stop_timeout)

    def start(self, name: str) -> None:
        self._container(name).start()

    def status(self, name: str) -> str:
        c = self._container(name)
        c.reload()
        return c.status


# ---------------------------------------------------------------- restricted record
class RestrictedStore:
    """Ground-truth side of the experiment record, kept apart from the monitored services."""

    def __init__(self, directory: str | os.PathLike = DEFAULT_RESTRICTED_DIR):
        self.dir = Path(directory)
        (self.dir / "runs").mkdir(parents=True, exist_ok=True)

    def _run_path(self, run_id: str) -> Path:
        if not _RUN_ID.fullmatch(run_id or ""):
            raise ChaosError("INVALID_RUN_ID", "run_id may only contain letters, digits, '_', '-' and '.'")
        return self.dir / "runs" / f"{run_id}.json"

    def save_run(self, run: dict) -> None:
        path = self._run_path(run["run_id"])
        fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(run, fh, indent=2)
        os.replace(tmp, path)

    def load_run(self, run_id: str) -> dict | None:
        path = self._run_path(run_id)
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def active_run(self) -> dict | None:
        for path in sorted((self.dir / "runs").glob("*.json")):
            run = json.loads(path.read_text(encoding="utf-8"))
            if run["status"] in ("active", "reset_failed"):
                return run
        return None

    def log_event(self, event: str, **fields) -> None:
        with open(self.dir / "injection_log.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"timestamp": _now(), "event": event, **fields}) + "\n")


# ---------------------------------------------------------------- injector
class ChaosInjector:
    def __init__(self, docker=None, restricted_dir: str | os.PathLike = DEFAULT_RESTRICTED_DIR,
                 state_provider: Callable[[str], dict] = docker_reader.get_container_info,
                 health_provider: Callable[[], dict] = health_checks.check_all_services,
                 reset_timeout: float = 90.0, poll_seconds: float = 2.0,
                 sleep: Callable[[float], None] = time.sleep,
                 monotonic: Callable[[], float] = time.monotonic,
                 deployer=None, load=None, config=None, hooks=None,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 quiet_seconds: float = API_QUIET_SECONDS):
        self.docker = docker or DockerController()
        self.store = RestrictedStore(restricted_dir)
        self._deployer, self._load, self._config, self._hooks = deployer, load, config, hooks
        self._runner: MethodRunner | None = None
        self._now, self.quiet_seconds = now, quiet_seconds
        self.state_provider = state_provider
        self.health_provider = health_provider
        self.reset_timeout, self.poll_seconds = reset_timeout, poll_seconds
        self._sleep, self._mono = sleep, monotonic

    @property
    def methods(self) -> MethodRunner:
        """Built on first use so that stop-only runs never need the other collaborators."""
        if self._runner is None:
            self._runner = MethodRunner(self.docker, self._deployer or FaultDeployer(),
                                        self._load or LoadController(self.store.dir), self._config or ConfigFaults(),
                                        self._hooks)
        return self._runner

    # -- public -------------------------------------------------------
    def list_scenarios(self) -> dict:
        return {"ok": True, "scenarios": [{"scenario_id": s.scenario_id, "title": s.title}
                                          for s in SCENARIOS.values()]}

    def status(self) -> dict:
        run = self.store.active_run()
        return {"ok": True, "active": run is not None, "run_id": run["run_id"] if run else None}

    def inject(self, scenario_ids, run_id: str | None = None) -> dict:
        try:
            return self._inject(scenario_ids, run_id)
        except ChaosError as exc:
            return _err(exc.code, exc.message)

    def reset(self, run_id: str | None = None) -> dict:
        try:
            return self._reset(run_id)
        except ChaosError as exc:
            return _err(exc.code, exc.message)

    def record_ground_truth(self, run_id: str, logger: ExperimentLogger) -> dict:
        """Write root_cause_actual into results.csv. Harness only; only after reset(); never overwrites."""
        try:
            run = self.store.load_run(run_id)
        except ChaosError as exc:
            return _err(exc.code, exc.message)
        if run is None:
            return _err("RUN_NOT_FOUND", f"No such run: {run_id}")
        if run["status"] != "completed":
            return _err("RUN_NOT_COMPLETE", "Ground truth is written only after the run is finished and reset.")
        updated, without_rows = 0, []
        groups: dict[str, list] = {}                                   # scenarios sharing one affected service
        for item in run["injected"]:
            scenario = SCENARIOS[item["scenario_id"]]
            groups.setdefault(scenario.target, []).append(scenario)
        for target, scenarios in groups.items():
            # One service has at most one incident row, so one root_cause_actual. When load and another
            # fault hit the same service, the fault is the recorded cause; the load is kept in the
            # restricted event log.
            primary = next((s for s in scenarios if s.method != "cpu_stress"), scenarios[0])
            try:
                n = logger.write_ground_truth(run_id, primary.expected_root_cause, target=target)
            except ExperimentLogError:
                return _err("GROUND_TRUTH_ALREADY_SET", "root_cause_actual is already set for this run.")
            updated += n
            if n == 0:
                without_rows.extend(s.scenario_id for s in scenarios)
            if len(scenarios) > 1:
                self.store.log_event("ground_truth_secondary", run_id=run_id, target=target,
                                     scenario_ids=[s.scenario_id for s in scenarios if s is not primary])
        self.store.log_event("ground_truth_written", run_id=run_id, rows_updated=updated)
        return {"ok": True, "rows_updated": updated, "scenarios_without_rows": without_rows}

    # -- internals ----------------------------------------------------
    def _inject(self, scenario_ids, run_id):
        ids = [scenario_ids] if isinstance(scenario_ids, str) else list(scenario_ids or [])
        if not ids:
            raise ChaosError("NO_SCENARIO", "Give at least one scenario id.")
        if len(set(ids)) != len(ids):
            raise ChaosError("DUPLICATE_SCENARIO", "A scenario can appear only once per run.")
        unknown = [i for i in ids if i not in SCENARIOS]
        if unknown:
            raise ChaosError("UNKNOWN_SCENARIO", f"Unknown scenario id(s): {unknown}")
        chosen = [SCENARIOS[i] for i in ids]
        for s in chosen:
            if s.method not in IMPLEMENTED_METHODS:
                raise ChaosError("NOT_IMPLEMENTED", f"Scenario {s.scenario_id} cannot be injected yet.")
        problem = combination_problem(chosen)
        if problem:
            raise ChaosError(*problem)
        chosen.sort(key=lambda s: INJECTION_ORDER[s.method])           # stable: see chaos/methods.py
        targets = list(dict.fromkeys(s.target for s in chosen))
        run_id = run_id or f"run-{uuid.uuid4().hex[:12]}"
        self.store._run_path(run_id)                                   # validates the id
        if self.store.active_run():
            raise ChaosError("RUN_ACTIVE", "A failure is already injected. Reset it first.")
        if self.store.load_run(run_id):
            raise ChaosError("RUN_EXISTS", f"run_id {run_id} was already used.")
        for t in targets:                                              # comparable starting state
            info = self.state_provider(t)
            if info.get("status") != "running" or info.get("health") not in ("healthy", None):
                raise ChaosError("TARGET_NOT_HEALTHY", f"{t} is not healthy; reset the system first.")
        prepared = {}
        for s in chosen:                                               # checks before ANYTHING is touched
            if s.method == "wrong_config_hook":
                self._require_quiet_api()
            try:
                prepared[s.scenario_id] = self.methods.preflight(s)
            except MethodError as exc:
                raise ChaosError(exc.code, exc.message) from None

        started = _now()                                               # "injection began"
        run = {"run_id": run_id, "scenario_ids": ids, "status": "active", "injected": [],
               "injection_timestamp": started, "reset_timestamp": None}
        self.store.save_run(run)
        self.store.log_event("inject_started", run_id=run_id, scenario_ids=ids)
        try:
            for s in chosen:
                # Recorded BEFORE acting, so a half-done injection can always be undone.
                item = {"scenario_id": s.scenario_id, "target": s.target, "method": s.method, "state": {}}
                run["injected"].append(item)
                self.store.save_run(run)
                item["state"] = self.methods.apply(s, run_id, prepared[s.scenario_id])
                self.store.save_run(run)
        except Exception:
            self._undo_all(run)                                        # roll back half-done injection
            run["status"] = "aborted"
            self.store.save_run(run)
            self.store.log_event("inject_aborted", run_id=run_id)
            raise ChaosError("INJECTION_FAILED", "Injection failed and was rolled back.") from None
        self.store.log_event("injected", run_id=run_id, scenario_ids=ids)
        return {"ok": True, "run_id": run_id, "injection_timestamp": started}

    def _require_quiet_api(self) -> None:
        """The wrong-configuration scenario needs the API image unchanged for 10+ minutes, so the
        Monitor's recent_deployment is false. Unknown creation time counts as 'not quiet' (fail closed)."""
        created = self.state_provider("banking-api").get("created_at")
        try:
            created_at = parse_iso(created) if created else None
        except ValueError:
            created_at = None
        if created_at is None:
            raise ChaosError("API_AGE_UNKNOWN", "Cannot tell how long the API has been running unchanged.")
        wait = self.quiet_seconds - (self._now() - created_at).total_seconds()
        if wait > 0:
            raise ChaosError("API_RECENTLY_CREATED", f"Wait about {int(wait) + 1} more seconds before injecting.")

    def _undo_all(self, run: dict) -> list[str]:
        """Undo every injected item, newest first. Keeps going after a failure; returns the failed methods."""
        failed = []
        for item in reversed(run["injected"]):
            try:
                self.methods.undo(item)
            except Exception:
                failed.append(item["method"])
        return failed

    def _reset(self, run_id):
        run = self.store.load_run(run_id) if run_id else self.store.active_run()
        if run is None:
            if run_id:
                raise ChaosError("RUN_NOT_FOUND", f"No such run: {run_id}")
            return {"ok": True, "reset": False, "message": "Nothing to reset."}
        if run["status"] == "completed":
            return {"ok": True, "reset": False, "run_id": run["run_id"], "message": "Already reset."}
        failed = self._undo_all(run)
        if failed:                                                      # e.g. configuration could not be restored
            run["status"] = "reset_failed"
            self.store.save_run(run)
            self.store.log_event("reset_failed", run_id=run["run_id"])
            raise ChaosError("RESET_INCOMPLETE", "Some changes could not be undone; fix the cause and reset again.")
        began = self._mono()
        while True:
            if self.health_provider().get("all_healthy"):
                break
            if self._mono() - began >= self.reset_timeout:
                run["status"] = "reset_failed"
                self.store.save_run(run)
                self.store.log_event("reset_failed", run_id=run["run_id"])
                raise ChaosError("RESET_TIMEOUT", "Services did not become healthy in time; try reset again.")
            self._sleep(self.poll_seconds)
        run["status"], run["reset_timestamp"] = "completed", _now()
        self.store.save_run(run)
        self.store.log_event("reset", run_id=run["run_id"])
        return {"ok": True, "reset": True, "run_id": run["run_id"], "reset_timestamp": run["reset_timestamp"],
                "seconds_to_healthy": round(self._mono() - began, 1)}


# ---------------------------------------------------------------- module-level interface
_default: ChaosInjector | None = None


def _injector() -> ChaosInjector:
    global _default
    if _default is None:
        _default = ChaosInjector()
    return _default


def inject_failure(scenario_ids, run_id: str | None = None) -> dict:
    return _injector().inject(scenario_ids, run_id)


def reset_failure(run_id: str | None = None) -> dict:
    return _injector().reset(run_id)


def list_scenarios() -> dict:
    return _injector().list_scenarios()


def chaos_status() -> dict:
    return _injector().status()
