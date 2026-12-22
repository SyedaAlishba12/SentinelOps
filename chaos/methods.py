"""How each failure is created and undone (Member 3). RESTRICTED, like chaos/scenarios.py.

Agent-side code never imports this package. Nothing here writes a scenario name anywhere except
the restricted record kept by the injector.

Methods (the `method` field of a scenario):
  stop_container     docker stop / start of one of the four containers          (S1-S4)
  cpu_stress         a separate load process hitting the API from outside        (S5)
  memory_leak_hook   redeploy the API image it already runs, with a hook switched on   (S6)
  slow_query_hook    same, with the slow-query hook switched on                   (S8)
  bad_deployment     redeploy the API from the second image version               (S7)
  wrong_config_hook  write an incorrect but valid setting through Member 2's config module (S9)

Redeploys go through executor.compose_ops.ComposeOps - the one narrow, fixed-command wrapper
around `docker compose up -d --no-deps --no-build --pull never <service>` - so there is no second
place that starts processes for Docker. Hooks are switched on by an environment variable that
Compose passes to the API container (API_FAULT_HOOKS -> FAULT_HOOKS); switching them off is a
redeploy of the same image without it. Because the image does not change, the Monitor's
recent_deployment stays false for hook scenarios - only the bad-deployment scenario changes the image.
"""
from __future__ import annotations

import importlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from monitor import env

HOOK_ENV_VARIABLE = "API_FAULT_HOOKS"           # Compose variable; the container sees FAULT_HOOKS
ALLOWED_HOOKS = frozenset({"memory_leak", "slow_query"})
TAG_PATTERN = re.compile(r"[A-Za-z0-9_.\-]{1,64}")
CONFIG_KEY_PATTERN = re.compile(r"[a-z][a-z0-9_.\-]{0,63}")
NEUTRAL_CONFIG_SOURCE = "operator"               # same label an ordinary manual change would carry
API = "banking-api"

# Order in which one combined run is injected: image/hook changes first (they recreate the API),
# then configuration, then container stops, and the load last so it hits a settled API.
INJECTION_ORDER = {"bad_deployment": 0, "memory_leak_hook": 0, "slow_query_hook": 0,
                   "wrong_config_hook": 1, "stop_container": 2, "cpu_stress": 3}
DEPLOY_METHODS = frozenset({"bad_deployment", "memory_leak_hook", "slow_query_hook"})


class MethodError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def combination_problem(chosen) -> tuple[str, str] | None:
    """(error_code, message) if two scenarios in one run cannot coexist, else None."""
    for i, a in enumerate(chosen):
        for b in chosen[i + 1:]:
            if "stop_container" in (a.method, b.method) and a.target == b.target:
                return "TARGET_CONFLICT", "A stopped service cannot also be given another fault."
            if a.method in DEPLOY_METHODS and b.method in DEPLOY_METHODS:
                return "TARGET_CONFLICT", "Two scenarios in one run cannot both redeploy the same service."
            if a.method == b.method and a.method != "stop_container":
                return "TARGET_CONFLICT", "The same kind of fault cannot be injected twice in one run."
            if {a.method, b.method} == {"bad_deployment", "wrong_config_hook"}:
                return "INCOMPATIBLE_SCENARIOS", "These scenarios cannot be combined in one run."
    return None


# ---------------------------------------------------------------- redeploy (hooks / image version)
class FaultDeployer:
    """Recreates banking-api through Compose with a chosen image tag and hook list."""

    def __init__(self, compose=None, runner=subprocess.run, image_lookup=None):
        from executor.compose_ops import ComposeOps

        self._env_for_hooks: dict[str, str] = {}

        def runner_with_hooks(command, **kwargs):
            kwargs["env"] = {**kwargs.get("env", os.environ), HOOK_ENV_VARIABLE: self._env_for_hooks[HOOK_ENV_VARIABLE]}
            return runner(command, **kwargs)

        self.compose = compose or ComposeOps(runner=runner_with_hooks)
        self._image_lookup = image_lookup or _docker_image_exists

    def known_good_tag(self) -> str:
        return self.compose.known_good(API)[0]

    def image_exists(self, tag: str) -> bool:
        if not TAG_PATTERN.fullmatch(tag or ""):
            return False
        return bool(self._image_lookup(f"sentinelops/banking-api:{tag}"))

    def deploy(self, tag: str, hooks: list[str]) -> None:
        if not TAG_PATTERN.fullmatch(tag or ""):
            raise MethodError("INVALID_TAG", "Invalid image version.")
        bad = [h for h in hooks if h not in ALLOWED_HOOKS]
        if bad:
            raise MethodError("INVALID_HOOK", "Unknown hook.")
        self._env_for_hooks[HOOK_ENV_VARIABLE] = ",".join(sorted(hooks))
        ok, message = self.compose.deploy(API, tag)
        if not ok:
            raise MethodError("DEPLOY_FAILED", message)


def _docker_image_exists(reference: str) -> bool:
    try:
        import docker
        from docker.errors import ImageNotFound

        try:
            docker.from_env(timeout=10).images.get(reference)
            return True
        except ImageNotFound:
            return False
    except Exception:
        return False


# ---------------------------------------------------------------- load process
class LoadController:
    """Starts / stops the separate load process. It stops itself on a stop file or a deadline."""

    def __init__(self, directory: str | os.PathLike, spawn=subprocess.Popen, python: str = sys.executable):
        self.dir = Path(directory) / "load"
        self.dir.mkdir(parents=True, exist_ok=True)
        self._spawn, self._python = spawn, python

    def start(self, run_id: str, threads: int, path: str, seconds: int) -> dict:
        from chaos.load import validate_path

        port = env.host_port("API_HOST_PORT", 8000)
        url = f"http://127.0.0.1:{port}{validate_path(path)}"
        stop_file = self.dir / f"{run_id}.stop"
        if stop_file.exists():
            stop_file.unlink()
        command = [self._python, "-m", "chaos.load", "--url", url, "--threads", str(int(threads)),
                   "--seconds", str(int(seconds)), "--stop-file", str(stop_file)]
        flags = 0
        if os.name == "nt":      # keep running after this process exits, without a console window
            flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        try:
            proc = self._spawn(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, shell=False, creationflags=flags)
        except OSError:
            raise MethodError("LOAD_START_FAILED", "The load process could not be started.") from None
        return {"stop_file": str(stop_file), "pid": getattr(proc, "pid", None)}

    def stop(self, state: dict) -> None:
        Path(state["stop_file"]).write_text("stop", encoding="utf-8")


# ---------------------------------------------------------------- configuration
class ConfigFaults:
    """Writes / restores a setting through Member 2's configuration module (fail closed)."""

    def _module(self):
        env.ensure_host_database_url()
        try:
            module = importlib.import_module(env.CONFIG_MODULE)
        except ImportError:
            raise MethodError("CONFIG_SERVICE_UNAVAILABLE", "Configuration service is not available.") from None
        for name in ("inspect_configuration", "set_config_value", "restore_config_version"):
            if not callable(getattr(module, name, None)):
                raise MethodError("CONFIG_SERVICE_UNAVAILABLE", "Configuration service is incomplete.")
        return module

    @staticmethod
    def _ok(result) -> bool:
        return isinstance(result, dict) and result.get("ok") is True

    def current_version(self, key: str) -> int:
        """Active version number of `key` (needed to restore it later)."""
        if not CONFIG_KEY_PATTERN.fullmatch(key or ""):
            raise MethodError("INVALID_CONFIG_KEY", "Invalid configuration key.")
        result = self._module().inspect_configuration(key)
        if not self._ok(result):
            raise MethodError("CONFIG_SERVICE_UNAVAILABLE", "Configuration could not be read.")
        version = _find_version(result, key)
        if version is None:
            raise MethodError("CONFIG_VERSION_UNKNOWN", "The current configuration version could not be determined.")
        return version

    def apply(self, key: str, value) -> None:
        result = self._module().set_config_value(key, value, NEUTRAL_CONFIG_SOURCE)
        if not self._ok(result):
            raise MethodError("CONFIG_WRITE_FAILED", "The configuration change was refused.")

    def restore(self, key: str, version: int) -> None:
        result = self._module().restore_config_version(key, version)
        if not self._ok(result):
            raise MethodError("CONFIG_RESTORE_FAILED", "The configuration could not be restored.")


def _find_version(result: dict, key: str) -> int | None:
    """Tolerant reader for Member 2's inspect_configuration(key) result (exact shape unconfirmed)."""
    def as_int(v):
        return v if isinstance(v, int) and not isinstance(v, bool) else None

    candidates = [result]
    for field in ("setting", "active", "current"):
        if isinstance(result.get(field), dict):
            candidates.append(result[field])
    for field in ("settings", "items", "configuration"):
        if isinstance(result.get(field), list):
            candidates += [x for x in result[field] if isinstance(x, dict) and x.get("key") in (key, None)]
    for item in candidates:
        for name in ("version", "active_version", "current_version"):
            if as_int(item.get(name)) is not None:
                return item[name]
    return None


# ---------------------------------------------------------------- dispatcher
class MethodRunner:
    def __init__(self, docker, deployer: FaultDeployer, load: LoadController, config: ConfigFaults):
        self.docker, self.deployer, self.load, self.config = docker, deployer, load, config

    # -- checks that must pass BEFORE anything is touched -------------
    def preflight(self, scenario) -> dict:
        """Returns data apply() needs (e.g. the configuration version to restore later)."""
        method = scenario.method
        if method == "bad_deployment":
            tag = self._tag(scenario)
            if not self.deployer.image_exists(tag):
                raise MethodError("IMAGE_MISSING", "The required image version has not been built yet.")
            return {"tag": tag}
        if method == "wrong_config_hook":
            key, value = self._config_fault(scenario)
            return {"key": key, "value": value, "previous_version": self.config.current_version(key)}
        return {}

    @staticmethod
    def _tag(scenario) -> str:
        tag = os.environ.get("FAULTY_API_TAG") or scenario.params.get("tag", "")
        if not TAG_PATTERN.fullmatch(tag):
            raise MethodError("INVALID_TAG", "Invalid image version.")
        return tag

    @staticmethod
    def _config_fault(scenario) -> tuple[str, object]:
        key = os.environ.get("CHAOS_S9_KEY") or scenario.params["key"]
        raw = os.environ.get("CHAOS_S9_VALUE")
        value = scenario.params["value"]
        if raw is not None:
            try:
                value = json.loads(raw)
            except ValueError:
                raise MethodError("INVALID_CONFIG_VALUE", "CHAOS_S9_VALUE must be valid JSON.") from None
        return key, value

    # -- create / undo ------------------------------------------------
    def apply(self, scenario, run_id: str, prepared: dict) -> dict:
        method = scenario.method
        if method == "stop_container":
            self.docker.stop(scenario.target)
            return {}
        if method == "cpu_stress":
            p = scenario.params
            return self.load.start(run_id, p["threads"], p["path"], p["seconds"])
        if method in ("memory_leak_hook", "slow_query_hook"):
            self.deployer.deploy(self.deployer.known_good_tag(), [scenario.params["hook"]])
            return {}
        if method == "bad_deployment":
            self.deployer.deploy(prepared["tag"], [])
            return {"tag": prepared["tag"]}
        if method == "wrong_config_hook":
            self.config.apply(prepared["key"], prepared["value"])
            return {"key": prepared["key"], "previous_version": prepared["previous_version"]}
        raise MethodError("NOT_IMPLEMENTED", "Unknown method.")

    def undo(self, item: dict) -> None:
        """Idempotent: safe to run again after a partial reset."""
        method, state = item["method"], item.get("state") or {}
        if method == "stop_container":
            if self.docker.status(item["target"]) != "running":
                self.docker.start(item["target"])
        elif method == "cpu_stress":
            self.load.stop(state)
        elif method in DEPLOY_METHODS:
            self.deployer.deploy(self.deployer.known_good_tag(), [])
        elif method == "wrong_config_hook":
            self.config.restore(state["key"], state["previous_version"])
