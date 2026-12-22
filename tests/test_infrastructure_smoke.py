"""Integration smoke test for the Docker stack (Member 3).

Skipped automatically when Docker is unavailable or the stack is not running, so it
never breaks the normal unit-test run. To exercise it:

  docker compose --env-file .env -f infrastructure/docker-compose.yml up -d --build
  python -m pytest tests/test_infrastructure_smoke.py -v
"""
import os
import socket
import urllib.request

import pytest
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass
docker = pytest.importorskip("docker")

SERVICES = ("banking-api", "postgres", "redis", "payment-worker")
API_PORT = int(os.getenv("API_HOST_PORT", "8000"))
REDIS_PORT = int(os.getenv("REDIS_HOST_PORT", "6379"))
POSTGRES_PORT = int(os.getenv("POSTGRES_HOST_PORT", "5432"))


@pytest.fixture(scope="module")
def client():
    try:
        c = docker.from_env()
        c.ping()
    except Exception as exc:  # daemon not running / not installed
        pytest.skip(f"Docker daemon unavailable: {exc}")
    return c


def _container(client, name):
    try:
        return client.containers.get(name)
    except docker.errors.NotFound:
        pytest.skip(f"Stack not running ({name} not found)")


@pytest.mark.parametrize("name", SERVICES)
def test_container_running_and_healthy(client, name):
    c = _container(client, name)
    c.reload()
    state = c.attrs["State"]
    assert state["Status"] == "running"
    assert state["Health"]["Status"] == "healthy"


@pytest.mark.parametrize("name", SERVICES)
def test_restart_policy_is_unless_stopped(client, name):
    c = _container(client, name)
    assert c.attrs["HostConfig"]["RestartPolicy"]["Name"] == "unless-stopped"


def test_postgres_data_is_on_a_named_volume(client):
    mounts = _container(client, "postgres").attrs["Mounts"]
    assert any(m["Destination"] == "/var/lib/postgresql/data" and m["Type"] == "volume" for m in mounts)


def test_redis_answers_ping(client):
    _container(client, "redis")
    with socket.create_connection(("127.0.0.1", REDIS_PORT), timeout=3) as s:
        s.sendall(b"PING\r\n")
        assert s.recv(16).startswith(b"+PONG")


def test_postgres_port_reachable(client):
    _container(client, "postgres")
    socket.create_connection(("127.0.0.1", POSTGRES_PORT), timeout=3).close()


def test_api_health_endpoint(client):
    _container(client, "banking-api")
    with urllib.request.urlopen(f"http://127.0.0.1:{API_PORT}/health", timeout=3) as r:
        assert r.status == 200


def test_services_share_one_network(client):
    nets = {n for name in SERVICES for n in _container(client, name).attrs["NetworkSettings"]["Networks"]}
    assert nets == {"sentinelops_sentinelops-net"}
