import pytest
from fastapi.testclient import TestClient

from banking.fault_hooks.bad_release import DEFECTIVE_REVISION
from banking.main import app
from banking.version import DEFAULT_REVISION, get_revision


@pytest.fixture
def client(api):
    # `api` installs the temporary test database; this client shows errors as 500s
    return TestClient(app, raise_server_exceptions=False)


def login(client):
    r = client.post("/login", json={"username": "ali", "password": "demo1234"})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_default_revision(monkeypatch):
    monkeypatch.delenv("APP_REVISION", raising=False)
    assert get_revision() == DEFAULT_REVISION


def test_revision_comes_from_the_environment(monkeypatch):
    monkeypatch.setenv("APP_REVISION", "2.5.0")
    assert get_revision() == "2.5.0"


def test_health_reports_the_running_revision(client, monkeypatch):
    monkeypatch.setenv("APP_REVISION", "1.0.0")
    assert client.get("/health").json() == {"status": "ok", "revision": "1.0.0"}


def test_good_revision_works_with_hooks_enabled(client, monkeypatch):
    monkeypatch.setenv("FAULT_HOOKS_ENABLED", "true")
    monkeypatch.setenv("APP_REVISION", "1.0.0")
    headers = login(client)
    assert client.get("/accounts", headers=headers).status_code == 200
    assert client.get("/transactions", headers=headers).status_code == 200


def test_defective_revision_fails_every_authenticated_request(client, monkeypatch):
    monkeypatch.setenv("FAULT_HOOKS_ENABLED", "true")
    monkeypatch.setenv("APP_REVISION", DEFECTIVE_REVISION)
    assert client.post("/login", json={"username": "ali", "password": "demo1234"}).status_code == 200
    headers = login(client)
    for path in ("/accounts", "/transactions", "/me"):
        assert client.get(path, headers=headers).status_code == 500


def test_defective_revision_still_answers_health_checks(client, monkeypatch):
    monkeypatch.setenv("FAULT_HOOKS_ENABLED", "true")
    monkeypatch.setenv("APP_REVISION", DEFECTIVE_REVISION)
    assert client.get("/health").status_code == 200
    assert client.get("/health/ready").status_code == 200


def test_invalid_tokens_are_still_rejected_normally(client, monkeypatch):
    monkeypatch.setenv("FAULT_HOOKS_ENABLED", "true")
    monkeypatch.setenv("APP_REVISION", DEFECTIVE_REVISION)
    assert client.get("/accounts", headers={"Authorization": "Bearer nonsense"}).status_code == 401
    assert client.get("/accounts").status_code == 401


def test_defective_revision_is_harmless_outside_the_test_environment(client, monkeypatch):
    monkeypatch.delenv("FAULT_HOOKS_ENABLED", raising=False)
    monkeypatch.setenv("APP_REVISION", DEFECTIVE_REVISION)
    headers = login(client)
    assert client.get("/accounts", headers=headers).status_code == 200


def test_rolling_back_to_the_good_revision_fixes_it(client, monkeypatch):
    monkeypatch.setenv("FAULT_HOOKS_ENABLED", "true")
    monkeypatch.setenv("APP_REVISION", DEFECTIVE_REVISION)
    headers = login(client)
    assert client.get("/accounts", headers=headers).status_code == 500
    monkeypatch.setenv("APP_REVISION", "1.0.0")
    assert client.get("/accounts", headers=headers).status_code == 200  # same token works again