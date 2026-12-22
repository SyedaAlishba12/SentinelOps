"""READ-ONLY view of Docker container state for the Monitor and health checks.

Only inspection calls live here (containers.get, attrs, stats, logs). Nothing in this
module starts, stops, restarts, execs into or removes anything - recovery actions
belong to executor/ and nowhere else.
"""
from __future__ import annotations

from datetime import datetime, timezone


def normalise_docker_time(value: str | None) -> str | None:
    """Docker timestamps have nanoseconds ('2026-12-19T10:00:00.123456789Z'); return ISO-8601 UTC (ms)."""
    if not value or value.startswith("0001-"):
        return None
    try:
        head, _, frac = value.rstrip("Z").partition(".")
        frac = (frac + "000000")[:6]
        dt = datetime.fromisoformat(f"{head}.{frac}").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def get_container_info(name: str) -> dict:
    """Return container state, or a status explaining why it is unavailable.

    status values: the Docker state ("running", "exited", "restarting", ...),
    "not_found" (no such container) or "docker_unavailable" (cannot talk to Docker).
    """
    base = {"found": None, "status": "docker_unavailable", "health": None, "image": None,
            "image_id": None, "created_at": None, "started_at": None, "restart_count": None,
            "error": None}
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
        "image_id": container.attrs.get("Image"),
        "created_at": normalise_docker_time(container.attrs.get("Created")),
        "started_at": normalise_docker_time(state.get("StartedAt")),
        "restart_count": container.attrs.get("RestartCount", 0),
        "error": None,
    }


def compute_stats(raw: dict, nano_cpus: int = 0) -> dict:
    """Turn a Docker stats sample into cpu_percent (of the container's CPU limit) and memory.

    cpu_percent is relative to the container's own limit (docker-compose 'cpus'), so a
    container pinned at its limit reads ~100 regardless of how many cores the host has.
    """
    out = {"cpu_percent": None, "memory_mb": None, "memory_percent": None}
    try:
        cpu, pre = raw["cpu_stats"], raw["precpu_stats"]
        cpu_delta = cpu["cpu_usage"]["total_usage"] - pre["cpu_usage"]["total_usage"]
        sys_delta = cpu.get("system_cpu_usage", 0) - pre.get("system_cpu_usage", 0)
        online = cpu.get("online_cpus") or len(cpu["cpu_usage"].get("percpu_usage") or []) or 1
        if sys_delta > 0 and cpu_delta >= 0:
            cores_used = cpu_delta / sys_delta * online
            limit_cores = nano_cpus / 1e9 if nano_cpus else online
            out["cpu_percent"] = round(cores_used / limit_cores * 100, 1)
    except (KeyError, TypeError, ZeroDivisionError):
        pass
    try:
        mem = raw["memory_stats"]
        cache = mem.get("stats", {}).get("inactive_file", mem.get("stats", {}).get("cache", 0))
        used = mem["usage"] - cache
        out["memory_mb"] = round(used / 1048576, 1)
        if mem.get("limit"):
            out["memory_percent"] = round(used / mem["limit"] * 100, 1)
    except (KeyError, TypeError):
        pass
    return out


def _get_container(name: str):
    import docker

    return docker.from_env(timeout=10).containers.get(name)


def get_container_stats(name: str) -> dict:
    """One CPU/memory sample (takes ~1-2 s). All values None if Docker is unavailable."""
    try:
        container = _get_container(name)
        nano = (container.attrs.get("HostConfig") or {}).get("NanoCpus") or 0
        return compute_stats(container.stats(stream=False), nano)
    except Exception:
        return {"cpu_percent": None, "memory_mb": None, "memory_percent": None}


def get_recent_logs(name: str, tail: int = 100) -> list[str]:
    """Last log lines of a container (INTERNAL use by the Monitor; diagnostic access to
    logs goes through monitoring.get_service_logs and the redaction layer)."""
    try:
        raw = _get_container(name).logs(tail=tail)
        return raw.decode("utf-8", errors="replace").splitlines()
    except Exception:
        return []


def read_logs(name: str, tail: int = 100) -> dict:
    """Raw last log lines for the diagnostic function get_service_logs.

    Returns {"status": "ok"|"not_found"|"docker_unavailable", "lines": [...]}.
    The lines are UNREDACTED - monitoring.get_service_logs must redact them before anything
    leaves the Monitor. Read-only (container.logs).
    """
    try:
        import docker
        from docker.errors import NotFound
    except ImportError:
        return {"status": "docker_unavailable", "lines": []}
    try:
        raw = docker.from_env(timeout=10).containers.get(name).logs(tail=max(1, int(tail)))
    except NotFound:
        return {"status": "not_found", "lines": []}
    except Exception:
        return {"status": "docker_unavailable", "lines": []}
    return {"status": "ok", "lines": raw.decode("utf-8", errors="replace").splitlines()}
