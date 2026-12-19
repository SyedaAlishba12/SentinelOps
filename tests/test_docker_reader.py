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
