"""The allowlist of recovery actions the Executor can actually perform (Member 3).

Only the host-side Executor has Docker access. Every handler takes a validated target and
parameters and returns (success, message). Handlers never receive free-text commands, and
nothing here can run a shell command, delete a volume or touch the banking database.

  restart_container       Docker SDK restart (also starts a stopped container)
  rollback_deployment     redeploy the KNOWN-GOOD image tag from configuration (executor/compose_ops.py)
  update_approved_config  Member 2's restore_config_version, via executor/config_service.py

A `precheck` runs BEFORE any approval is consumed, so a request that could never work
(missing image, key not on the allowlist) does not burn an approval.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from contracts.enums import RecoveryAction, ServiceName
from executor.compose_ops import ComposeError, ComposeOps
from executor.config_service import ConfigService
from executor.permissions import ExecutorError

RESTART_TIMEOUT_SECONDS = 10


class DockerOps:
    """The Executor's Docker SDK access: restart and inspect, for the four known containers."""

    @staticmethod
    def _check(name: str) -> None:
        if name not in {s.value for s in ServiceName}:
            raise ValueError("not an executor target")

    def _container(self, name: str):
        self._check(name)
        import docker

        return docker.from_env(timeout=60).containers.get(name)

    def restart(self, name: str) -> str:
        container = self._container(name)
        container.restart(timeout=RESTART_TIMEOUT_SECONDS)   # also starts a stopped container
        container.reload()
        return container.status

    def inspect(self, name: str) -> dict:
        container = self._container(name)
        container.reload()
        return {"status": container.status, "image": container.attrs.get("Config", {}).get("Image", "")}

    def image_exists(self, reference: str) -> bool:
        import docker
        from docker.errors import ImageNotFound

        try:
            docker.from_env(timeout=30).images.get(reference)
            return True
        except ImageNotFound:
            return False


@dataclass
class Ops:
    docker: DockerOps
    compose: ComposeOps
    config: ConfigService


# ---------------------------------------------------------------- handlers
def restart_container(target: ServiceName, parameters: dict, ops: Ops) -> tuple[bool, str]:
    status = ops.docker.restart(target.value)
    if status == "running":
        return True, f"Container {target.value} restarted"
    return False, f"Container {target.value} is '{status}' after restart"


def rollback_deployment(target: ServiceName, parameters: dict, ops: Ops) -> tuple[bool, str]:
    tag, reference = ops.compose.known_good(target.value)
    if ops.docker.inspect(target.value)["image"].endswith(f":{tag}"):
        return False, f"{target.value} already runs the known-good version; nothing to roll back"
    ok, message = ops.compose.deploy(target.value, tag)
    if not ok:
        return False, message
    after = ops.docker.inspect(target.value)
    if after["status"] == "running" and after["image"].endswith(f":{tag}"):
        return True, f"{target.value} rolled back to the known-good version"
    return False, f"{target.value} is '{after['status']}' after rollback"


def update_approved_config(target: ServiceName, parameters: dict, ops: Ops) -> tuple[bool, str]:
    return ops.config.restore(parameters["key"], parameters["version"])


HANDLERS: dict[RecoveryAction, Callable[[ServiceName, dict, Ops], tuple[bool, str]]] = {
    RecoveryAction.RESTART_CONTAINER: restart_container,
    RecoveryAction.ROLLBACK_DEPLOYMENT: rollback_deployment,
    RecoveryAction.UPDATE_APPROVED_CONFIG: update_approved_config,
}


# ---------------------------------------------------------------- prechecks (before approval is consumed)
def _precheck_rollback(target: ServiceName, parameters: dict, ops: Ops) -> None:
    try:
        tag, reference = ops.compose.known_good(target.value)
    except ComposeError as exc:
        raise ExecutorError("ROLLBACK_NOT_AVAILABLE", str(exc)) from None
    if not ops.docker.image_exists(reference):
        raise ExecutorError("ROLLBACK_IMAGE_MISSING", "The known-good image is not available locally.")


def _precheck_config(target: ServiceName, parameters: dict, ops: Ops) -> None:
    ops.config.validate(parameters["key"], parameters["version"])


PRECHECKS: dict[RecoveryAction, Callable[[ServiceName, dict, Ops], None]] = {
    RecoveryAction.ROLLBACK_DEPLOYMENT: _precheck_rollback,
    RecoveryAction.UPDATE_APPROVED_CONFIG: _precheck_config,
}
