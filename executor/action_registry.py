"""The allowlist of recovery actions the Executor can actually perform (Member 3).

Only the host-side Executor has Docker access. Every handler takes a validated target and
parameters and returns (success, message). Handlers never receive free-text commands, and the
module offers no way to run an arbitrary shell command, delete a volume or touch the database.

Registered now:  restart_container
Step 7:          rollback_deployment, update_approved_config  (not implemented -> refused cleanly)
"""
from __future__ import annotations

from typing import Callable

from contracts.enums import RecoveryAction, ServiceName

RESTART_TIMEOUT_SECONDS = 10


class DockerOps:
    """The Executor's Docker access. Restart only, for the four known containers."""

    def restart(self, name: str) -> str:
        if name not in {s.value for s in ServiceName}:
            raise ValueError("not an executor target")
        import docker

        container = docker.from_env(timeout=60).containers.get(name)
        container.restart(timeout=RESTART_TIMEOUT_SECONDS)   # also starts a stopped container
        container.reload()
        return container.status


def restart_container(target: ServiceName, parameters: dict, ops: DockerOps) -> tuple[bool, str]:
    status = ops.restart(target.value)
    if status == "running":
        return True, f"Container {target.value} restarted"
    return False, f"Container {target.value} is '{status}' after restart"


# action -> handler. An action missing from this table is refused with NOT_IMPLEMENTED.
HANDLERS: dict[RecoveryAction, Callable[[ServiceName, dict, DockerOps], tuple[bool, str]]] = {
    RecoveryAction.RESTART_CONTAINER: restart_container,
}
