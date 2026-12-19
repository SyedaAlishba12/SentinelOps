import re
from pathlib import Path

from monitor import docker_reader


def test_returns_structured_status_when_docker_is_unreachable(monkeypatch):
    monkeypatch.setenv("DOCKER_HOST", "tcp://127.0.0.1:1")  # nothing listens here
    info = docker_reader.get_container_info("redis")
    assert info["status"] == "docker_unavailable" and info["found"] is None


def test_docker_reader_is_read_only():
    """The Monitor side must never be able to change containers - that is the Executor's job."""
    src = Path(docker_reader.__file__).read_text()
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith(("#", '"""')))
    for forbidden in (r"\.start\(", r"\.stop\(", r"\.restart\(", r"\.kill\(", r"\.remove\(",
                      r"\.exec_run\(", r"\.run\(", r"\.pause\(", r"\.update\("):
        assert not re.search(forbidden, code), f"docker_reader must not call {forbidden}"


def test_compute_stats_relative_to_cpu_limit():
    raw = {
        "cpu_stats": {"cpu_usage": {"total_usage": 600_000_000}, "system_cpu_usage": 4_000_000_000, "online_cpus": 4},
        "precpu_stats": {"cpu_usage": {"total_usage": 100_000_000}, "system_cpu_usage": 2_000_000_000},
        "memory_stats": {"usage": 300 * 1048576, "limit": 512 * 1048576, "stats": {"inactive_file": 44 * 1048576}},
    }
    # 0.5e9 / 2e9 * 4 cores = 1.0 core used; limit is 1.0 core -> 100 %
    s = docker_reader.compute_stats(raw, nano_cpus=1_000_000_000)
    assert s["cpu_percent"] == 100.0
    assert s["memory_mb"] == 256.0 and s["memory_percent"] == 50.0
    # same usage against a 2-core limit -> 50 %
    assert docker_reader.compute_stats(raw, nano_cpus=2_000_000_000)["cpu_percent"] == 50.0


def test_compute_stats_tolerates_missing_data():
    assert docker_reader.compute_stats({}) == {"cpu_percent": None, "memory_mb": None, "memory_percent": None}


def test_normalise_docker_time():
    assert docker_reader.normalise_docker_time("2026-12-19T10:00:00.123456789Z") == "2026-12-19T10:00:00.123Z"
    assert docker_reader.normalise_docker_time("0001-01-01T00:00:00Z") is None
    assert docker_reader.normalise_docker_time(None) is None
    assert docker_reader.normalise_docker_time("garbage") is None


def test_logs_empty_when_docker_unavailable(monkeypatch):
    monkeypatch.setenv("DOCKER_HOST", "tcp://127.0.0.1:1")
    assert docker_reader.get_recent_logs("redis") == []
    assert docker_reader.get_container_stats("redis")["cpu_percent"] is None
