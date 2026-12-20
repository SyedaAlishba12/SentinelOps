"""Step 7: strict approval handling, rollback_deployment, update_approved_config."""
import json
import os
import re
import subprocess
import sys
import types
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest

from contracts.enums import ApprovalDecision, RecoveryAction, ServiceName
from contracts.schemas import ApprovalRecord, ExecutorResult
from executor import action_registry, compose_ops, config_service
from executor.compose_ops import ComposeError, ComposeOps
from executor.config_service import ConfigService
from executor.executor import Executor, Member4ApprovalGateway
from executor.permissions import ExecutorError

INCIDENT = str(uuid.uuid4())
APPROVAL = str(uuid.uuid4())


def refused(result, code):
    return result.get("ok") is False and result["error_code"] == code


def approved(action, target, parameters=None, **over):
    base = dict(approval_id=APPROVAL, incident_id=INCIDENT, action=action, target=target,
                parameters=parameters or {}, risk="high", status=ApprovalDecision.APPROVED, approver="human",
                requested_at=datetime.now(timezone.utc), decided_at=datetime.now(timezone.utc), consumed_at=None)
    base.update(over)
    return ApprovalRecord(**base)


class Gateway:
    def __init__(self, record=None, consume_result=True):
        self.record, self.consume_result, self.consumed = record, consume_result, []

    def get_approval(self, approval_id):
        return self.record

    def consume_approval(self, *args):
        self.consumed.append(args)
        return self.consume_result


class FakeDocker:
    """restart/inspect/image_exists with a tiny state machine for the banking-api image."""
    def __init__(self, image="sentinelops/banking-api:1.1.0", status="running", images=("sentinelops/banking-api:1.0.0",)):
        self.image, self.status, self.images, self.calls = image, status, set(images), []

    def restart(self, name):
        self.calls.append(("restart", name))
        return self.status

    def inspect(self, name):
        return {"status": self.status, "image": self.image}

    def image_exists(self, ref):
        return ref in self.images


class FakeCompose:
    def __init__(self, docker, ok=True, message="redeployed", tag="1.0.0", unavailable=False):
        self.docker, self.ok, self.message, self.tag, self.unavailable = docker, ok, message, tag, unavailable
        self.deployed = []

    def known_good(self, service):
        if self.unavailable:
            raise ComposeError("Rollback is not available for this service.")
        return self.tag, f"sentinelops/{service}:{self.tag}"

    def deploy(self, service, tag):
        self.deployed.append((service, tag))
        if self.ok:
            self.docker.image = f"sentinelops/{service}:{tag}"     # the redeploy really changes the image
        return self.ok, self.message


class FakeConfig:
    def __init__(self, allow=True, restore_ok=True):
        self.allow, self.restore_ok, self.validated, self.restored = allow, restore_ok, [], []

    def validate(self, key, version):
        self.validated.append((key, version))
        if not self.allow:
            raise ExecutorError("CONFIG_NOT_ALLOWED", "Configuration change refused by the allowlist (NOT_ALLOWED).")

    def restore(self, key, version):
        self.restored.append((key, version))
        return (True, f"Configuration {key} restored to version {version}") if self.restore_ok else (False, "Configuration restore failed (X)")


@pytest.fixture
def rig(tmp_path):
    docker = FakeDocker()
    compose, config = FakeCompose(docker), FakeConfig()
    gateway = Gateway(approved(RecoveryAction.ROLLBACK_DEPLOYMENT, ServiceName.BANKING_API))
    ex = Executor(docker_ops=docker, gateway=gateway, compose_ops=compose, config_service=config,
                  audit_path=tmp_path / "a.jsonl", lock_path=tmp_path / "l", lock_timeout=2)
    return ex, docker, compose, config, gateway


# ================================================================ strict approval handling
@pytest.mark.parametrize("bad", [{"ok": False, "error_code": "DB_ERROR", "message": "x"}, {"ok": True}, "yes", 1, None, [], {}])
def test_only_a_literal_True_counts_as_consumed(tmp_path, bad):
    """Member 4's functions return error DICTS instead of raising - and a dict is truthy."""
    docker = FakeDocker()
    gateway = Gateway(approved(RecoveryAction.RESTART_CONTAINER, ServiceName.POSTGRES), consume_result=bad)
    ex = Executor(docker_ops=docker, gateway=gateway, compose_ops=FakeCompose(docker), config_service=FakeConfig(),
                  audit_path=tmp_path / "a", lock_path=tmp_path / "l")
    assert refused(ex.execute_fix(INCIDENT, "restart_container", "postgres", {}, APPROVAL), "APPROVAL_CONSUME_FAILED")
    assert docker.calls == []                                   # NOTHING ran


def test_get_approval_error_dict_is_service_unavailable_not_a_crash(tmp_path):
    docker = FakeDocker()
    gateway = Gateway({"ok": False, "error_code": "DB_ERROR", "message": "locked"})
    ex = Executor(docker_ops=docker, gateway=gateway, compose_ops=FakeCompose(docker), config_service=FakeConfig(),
                  audit_path=tmp_path / "a", lock_path=tmp_path / "l")
    assert refused(ex.execute_fix(INCIDENT, "restart_container", "postgres", {}, APPROVAL), "APPROVAL_SERVICE_UNAVAILABLE")
    assert docker.calls == []


def test_member4_gateway_passes_the_raw_result_through(monkeypatch):
    fake_db = types.SimpleNamespace(consume_approval=lambda *a: {"ok": False, "error_code": "X", "message": "m"},
                                    get_approval=lambda i: None)
    monkeypatch.setitem(sys.modules, "sentinel_database", types.SimpleNamespace(db=fake_db))
    monkeypatch.setitem(sys.modules, "sentinel_database.db", fake_db)
    result = Member4ApprovalGateway().consume_approval("a", "i", "restart_container", "postgres", {})
    assert result is not True                                    # never coerced into True


# ================================================================ rollback_deployment
def test_rollback_redeploys_the_known_good_tag(rig):
    ex, docker, compose, _, gateway = rig
    result = ex.execute_fix(INCIDENT, "rollback_deployment", "banking-api", {}, APPROVAL)
    assert result["success"] is True and compose.deployed == [("banking-api", "1.0.0")]
    ExecutorResult.model_validate(result)
    assert len(gateway.consumed) == 1


def test_rollback_needs_an_approval(rig):
    ex, docker, compose, *_ = rig
    assert refused(ex.execute_fix(INCIDENT, "rollback_deployment", "banking-api", {}), "APPROVAL_REQUIRED")
    assert compose.deployed == []


def test_rollback_takes_no_parameters_so_agents_cannot_choose_a_version(rig):
    ex, docker, compose, *_ = rig
    for params in ({"tag": "6.6.6"}, {"image": "evil:latest"}, {"version": 3}):
        assert refused(ex.execute_fix(INCIDENT, "rollback_deployment", "banking-api", params, APPROVAL), "INVALID_PARAMETERS")
    assert compose.deployed == []


def test_rollback_is_not_allowed_for_postgres_or_redis(rig):
    ex, docker, compose, *_ = rig
    for t in ("postgres", "redis"):
        assert refused(ex.execute_fix(INCIDENT, "rollback_deployment", t, {}, APPROVAL), "POLICY_DENIED")


def test_missing_known_good_image_refuses_without_burning_the_approval(rig):
    ex, docker, compose, _, gateway = rig
    docker.images = set()
    assert refused(ex.execute_fix(INCIDENT, "rollback_deployment", "banking-api", {}, APPROVAL), "ROLLBACK_IMAGE_MISSING")
    assert gateway.consumed == [] and compose.deployed == []


def test_rollback_not_available_for_service_refuses_without_burning_the_approval(rig):
    ex, docker, compose, _, gateway = rig
    compose.unavailable = True
    assert refused(ex.execute_fix(INCIDENT, "rollback_deployment", "banking-api", {}, APPROVAL), "ROLLBACK_NOT_AVAILABLE")
    assert gateway.consumed == []


def test_already_on_known_good_is_reported_as_unsuccessful(rig):
    ex, docker, compose, *_ = rig
    docker.image = "sentinelops/banking-api:1.0.0"
    result = ex.execute_fix(INCIDENT, "rollback_deployment", "banking-api", {}, APPROVAL)
    assert result["success"] is False and "nothing to roll back" in result["message"]
    assert compose.deployed == []


def test_failed_redeploy_is_reported_and_approval_stays_consumed(rig):
    ex, docker, compose, _, gateway = rig
    compose.ok, compose.message = False, "Redeploy failed (compose exit code 1)."
    result = ex.execute_fix(INCIDENT, "rollback_deployment", "banking-api", {}, APPROVAL)
    assert result["success"] is False and "exit code 1" in result["message"]
    assert len(gateway.consumed) == 1


def test_rollback_that_leaves_the_container_down_is_a_failure(rig):
    ex, docker, compose, *_ = rig
    original = compose.deploy

    def deploy_then_crash(service, tag):
        out = original(service, tag)
        docker.status = "exited"
        return out
    compose.deploy = deploy_then_crash
    result = ex.execute_fix(INCIDENT, "rollback_deployment", "banking-api", {}, APPROVAL)
    assert result["success"] is False and "exited" in result["message"]


def test_rollback_works_for_the_worker_too(tmp_path):
    docker = FakeDocker(image="sentinelops/payment-worker:1.1.0", images=("sentinelops/payment-worker:1.0.0",))
    compose = FakeCompose(docker)
    gateway = Gateway(approved(RecoveryAction.ROLLBACK_DEPLOYMENT, ServiceName.PAYMENT_WORKER))
    ex = Executor(docker_ops=docker, gateway=gateway, compose_ops=compose, config_service=FakeConfig(),
                  audit_path=tmp_path / "a", lock_path=tmp_path / "l")
    assert ex.execute_fix(INCIDENT, "rollback_deployment", "payment-worker", {}, APPROVAL)["success"] is True


# ================================================================ update_approved_config
CFG = {"key": "max_connections", "version": 2}


@pytest.fixture
def cfg_rig(tmp_path):
    docker, config = FakeDocker(), FakeConfig()
    gateway = Gateway(approved(RecoveryAction.UPDATE_APPROVED_CONFIG, ServiceName.BANKING_API, CFG))
    ex = Executor(docker_ops=docker, gateway=gateway, compose_ops=FakeCompose(docker), config_service=config,
                  audit_path=tmp_path / "a", lock_path=tmp_path / "l")
    return ex, config, gateway


def test_config_update_happy_path(cfg_rig):
    ex, config, gateway = cfg_rig
    result = ex.execute_fix(INCIDENT, "update_approved_config", "banking-api", CFG, APPROVAL)
    assert result["success"] is True and "max_connections" in result["message"]
    assert config.validated == [("max_connections", 2)] and config.restored == [("max_connections", 2)]
    assert gateway.consumed[0][4] == CFG                         # approval consumed for the EXACT parameters


def test_config_update_only_allowed_for_the_api(cfg_rig):
    ex, config, _ = cfg_rig
    assert refused(ex.execute_fix(INCIDENT, "update_approved_config", "payment-worker", CFG, APPROVAL), "POLICY_DENIED")
    assert config.restored == []


@pytest.mark.parametrize("approved_params", [{"key": "max_connections", "version": 1},      # other version
                                              {"key": "pool_size", "version": 2}])           # other key
def test_approval_for_one_key_or_version_never_authorises_another(tmp_path, approved_params):
    docker, config = FakeDocker(), FakeConfig()
    gateway = Gateway(approved(RecoveryAction.UPDATE_APPROVED_CONFIG, ServiceName.BANKING_API, approved_params))
    ex = Executor(docker_ops=docker, gateway=gateway, compose_ops=FakeCompose(docker), config_service=config,
                  audit_path=tmp_path / "a", lock_path=tmp_path / "l")
    assert refused(ex.execute_fix(INCIDENT, "update_approved_config", "banking-api", CFG, APPROVAL), "APPROVAL_MISMATCH")
    assert config.restored == [] and gateway.consumed == []


def test_key_off_the_allowlist_is_refused_without_burning_the_approval(cfg_rig):
    ex, config, gateway = cfg_rig
    config.allow = False
    assert refused(ex.execute_fix(INCIDENT, "update_approved_config", "banking-api", CFG, APPROVAL), "CONFIG_NOT_ALLOWED")
    assert gateway.consumed == [] and config.restored == []


def test_failed_restore_is_reported_and_approval_stays_consumed(cfg_rig):
    ex, config, gateway = cfg_rig
    config.restore_ok = False
    result = ex.execute_fix(INCIDENT, "update_approved_config", "banking-api", CFG, APPROVAL)
    assert result["success"] is False and len(gateway.consumed) == 1


def test_config_parameters_are_validated_before_anything_else(cfg_rig):
    ex, config, gateway = cfg_rig
    for bad in ({"key": "x"}, {"key": "x", "version": "1"}, {"key": "a;b", "version": 1}, {}):
        assert refused(ex.execute_fix(INCIDENT, "update_approved_config", "banking-api", bad, APPROVAL), "INVALID_PARAMETERS")
    assert config.validated == []


# ---------------------------------------------------------------- the config bridge to Member 2 fails closed
def _install(monkeypatch, **functions):
    module = types.ModuleType("fake_config_module")
    for name, fn in functions.items():
        setattr(module, name, fn)
    monkeypatch.setitem(sys.modules, "fake_config_module", module)
    monkeypatch.setattr(config_service, "CONFIG_MODULE", "fake_config_module")


def test_config_module_missing_fails_closed(monkeypatch):
    monkeypatch.setattr(config_service, "CONFIG_MODULE", "no_such_module_anywhere")
    with pytest.raises(ExecutorError) as e:
        ConfigService().validate("k", 1)
    assert e.value.code == "CONFIG_SERVICE_UNAVAILABLE"


def test_config_function_missing_fails_closed(monkeypatch):
    _install(monkeypatch)                                       # module exists, functions do not
    with pytest.raises(ExecutorError) as e:
        ConfigService().validate("k", 1)
    assert e.value.code == "CONFIG_SERVICE_UNAVAILABLE"


@pytest.mark.parametrize("answer", [{"ok": False, "error_code": "NOT_ON_ALLOWLIST", "message": "m"}, None, "yes", {}, {"ok": "yes"}])
def test_only_ok_True_passes_the_allowlist(monkeypatch, answer):
    _install(monkeypatch, validate_config_change=lambda k, v: answer)
    with pytest.raises(ExecutorError) as e:
        ConfigService().validate("k", 1)
    assert e.value.code == "CONFIG_NOT_ALLOWED"


def test_config_bridge_happy_path(monkeypatch):
    calls = []
    _install(monkeypatch, validate_config_change=lambda k, v: {"ok": True},
             restore_config_version=lambda k, v: calls.append((k, v)) or {"ok": True})
    svc = ConfigService()
    svc.validate("k", 3)
    assert svc.restore("k", 3) == (True, "Configuration k restored to version 3") and calls == [("k", 3)]


@pytest.mark.parametrize("answer", [{"ok": False, "error_code": "VERSION_UNKNOWN"}, None, "done", {"success": True}])
def test_restore_result_must_be_ok_True(monkeypatch, answer):
    _install(monkeypatch, restore_config_version=lambda k, v: answer)
    ok, message = ConfigService().restore("k", 1)
    assert ok is False and "failed" in message


def test_restore_never_echoes_member2s_free_text(monkeypatch):
    _install(monkeypatch, restore_config_version=lambda k, v: {"ok": False, "error_code": "E1", "message": "password=hunter2"})
    assert "hunter2" not in ConfigService().restore("k", 1)[1]


# ================================================================ ComposeOps: the one place a process starts
class Runner:
    def __init__(self, returncode=0, raises=None):
        self.returncode, self.raises, self.calls = returncode, raises, []

    def __call__(self, command, **kwargs):
        self.calls.append((command, kwargs))
        if self.raises:
            raise self.raises
        return subprocess.CompletedProcess(command, self.returncode, "", "")


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "infrastructure").mkdir()
    (tmp_path / "infrastructure" / "docker-compose.yml").write_text("name: x\n")
    (tmp_path / "infrastructure" / "docker-compose.stubs.yml").write_text("services: {}\n")
    return tmp_path


def test_compose_command_is_a_fixed_safe_list(repo, monkeypatch):
    monkeypatch.delenv(compose_ops.OVERRIDES_VARIABLE, raising=False)
    runner = Runner()
    ok, message = ComposeOps(runner=runner, repo_root=repo).deploy("banking-api", "1.0.0")
    command, kwargs = runner.calls[0]
    assert ok is True
    assert command == ["docker", "compose", "--env-file", str(repo / ".env"), "-f",
                       str(repo / "infrastructure" / "docker-compose.yml"),
                       "up", "-d", "--no-deps", "--no-build", "--pull", "never", "banking-api"]
    assert kwargs["shell"] is False and kwargs["cwd"] == repo and kwargs["timeout"] > 0
    assert kwargs["env"]["API_IMAGE_TAG"] == "1.0.0"
    for forbidden in ("down", "rm", "-v", "--volumes", "--remove-orphans", "build", "pull"):
        assert forbidden not in command


def test_worker_uses_its_own_tag_variable(repo):
    runner = Runner()
    ComposeOps(runner=runner, repo_root=repo).deploy("payment-worker", "1.0.0")
    assert runner.calls[0][1]["env"]["WORKER_IMAGE_TAG"] == "1.0.0"


@pytest.mark.parametrize("tag", ["", "1.0.0; rm -rf /", "$(id)", "a b", "x" * 65, "../x", None])
def test_bad_tags_never_reach_the_process(repo, tag):
    runner = Runner()
    ok, _ = ComposeOps(runner=runner, repo_root=repo).deploy("banking-api", tag)
    assert ok is False and runner.calls == []


@pytest.mark.parametrize("service", ["postgres", "redis", "banking-api; ls", "", "../x"])
def test_only_two_services_can_be_redeployed(repo, service):
    runner = Runner()
    with pytest.raises(ComposeError):
        ComposeOps(runner=runner, repo_root=repo).command(service)
    assert runner.calls == []


def test_known_good_tag_comes_from_configuration(repo, monkeypatch):
    ops = ComposeOps(runner=Runner(), repo_root=repo)
    monkeypatch.delenv("KNOWN_GOOD_API_TAG", raising=False)
    assert ops.known_good("banking-api") == ("1.0.0", "sentinelops/banking-api:1.0.0")
    monkeypatch.setenv("KNOWN_GOOD_API_TAG", "2.3.1")
    assert ops.known_good("banking-api") == ("2.3.1", "sentinelops/banking-api:2.3.1")
    monkeypatch.setenv("KNOWN_GOOD_API_TAG", "bad tag; rm")
    with pytest.raises(ComposeError):
        ops.known_good("banking-api")


def test_dev_override_files_are_added_but_validated(repo, monkeypatch):
    monkeypatch.setenv(compose_ops.OVERRIDES_VARIABLE, "infrastructure/docker-compose.stubs.yml")
    command = ComposeOps(runner=Runner(), repo_root=repo).command("banking-api")
    assert command.count("-f") == 2 and str(repo / "infrastructure" / "docker-compose.stubs.yml") in command
    for bad in ("../outside.yml", "infrastructure/missing.yml", "infrastructure/docker-compose.yml.txt", "/etc/passwd"):
        monkeypatch.setenv(compose_ops.OVERRIDES_VARIABLE, bad)
        with pytest.raises(ComposeError):
            ComposeOps(runner=Runner(), repo_root=repo).command("banking-api")


@pytest.mark.parametrize("runner,expect", [
    (Runner(returncode=1), "compose exit code 1"),
    (Runner(raises=subprocess.TimeoutExpired("docker", 1)), "timed out"),
    (Runner(raises=FileNotFoundError()), "could not be started"),
])
def test_compose_failures_are_reported_without_raw_output(repo, runner, expect):
    ok, message = ComposeOps(runner=runner, repo_root=repo).deploy("banking-api", "1.0.0")
    assert ok is False and expect in message


def test_compose_ops_source_never_enables_a_shell():
    code = Path(compose_ops.__file__).read_text()
    assert "shell=False" in code and not re.search(r"shell\s*=\s*True", code)
    assert not re.search(r"os\.system|os\.popen|Popen", code)
