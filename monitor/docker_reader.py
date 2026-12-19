"""READ-ONLY view of Docker container state for the Monitor and health checks.

Only inspection calls live here (containers.get + attrs). Nothing in this module
starts, stops, restarts, execs into or removes anything - recovery actions belong
to executor/ and nowhere else.
"""
from __future__ import annotations


def get_container_info(name: str) -> dict:
    """Return container state, or a status explaining why it is unavailable.

    status values: the Docker state ("running", "exited", "restarting", ...),
    "not_found" (no such container) or "docker_unavailable" (cannot talk to Docker).
    """
    base = {"found": None, "status": "docker_unavailable", "health": None,
            "image": None, "started_at": None, "restart_count": None, "error": None}
    try:
        import docker
        from docker.errors import NotFound
    except ImportError:
        return {**base, "error": "docker package not installed"}

    try:
        container = docker.from_env(timeout=5).containers.get(name)
    except NotFound:
        return {**base, "found": False, "status": "not_found"}
    except Exception as exc:  # daemon off, permission problem, timeout ...
        return {**base, "error": type(exc).__name__}

    state = container.attrs.get("State", {})
    return {
        "found": True,
        "status": state.get("Status"),
        "health": (state.get("Health") or {}).get("Status"),  # healthy/unhealthy/starting/None
        "image": container.attrs.get("Config", {}).get("Image"),
        "started_at": state.get("StartedAt"),
        "restart_count": container.attrs.get("RestartCount", 0),
        "error": None,
    }
