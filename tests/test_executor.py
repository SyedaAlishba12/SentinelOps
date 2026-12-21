import json
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest

import contracts.policy as policy_module
from contracts.enums import ApprovalDecision, RecoveryAction, ServiceName
from contracts.schemas import ApprovalRecord, ExecutorResult
from executor import action_registry, executor as executor_module, permissions
from executor.executor import Executor
from executor.permissions import ExecutorError, validate_parameters

INCIDENT = str(uuid.uuid4())
APPROVAL = str(uuid.uuid4())


class Events(list):
    """Shared, ordered record of everything that touched Docker or the approval store."""


class FakeDocker:
    def __init__(self, events, status="running", boom=False, delay=0.0):
        self.events, self.status, self.boom, self.delay = events, status, boom, delay
        self.active = self.max_active = 0
        self._guard = threading.Lock()

    def restart(self, name):
        with self._guard:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            self.events.append(("restart", name))
            if self.delay:
                time.sleep(self.delay)
            if self.boom:
                raise RuntimeError("password=hunter2 leaked in docker error")
            return self.status
        finally:
            with self._guard:
                self.active -= 1


class FakeGateway:
    def __init__(self, events, record=None, consume_result=True, get_raises=False):
        self.events, self.record, self.consume_result, self.get_raises = events, record, consume_result, get_raises
        self.consumed = []

    def get_approval(self, approval_id):
        self.events.append(("get_approval", approval_id))
        if self.get_raises:
            raise RuntimeError("db down")
        return self.record

    def consume_approval(self, approval_id, incident_id, action, target, parameters):
        self.events.append(("consume", approval_id))
        self.consumed.append((approval_id, incident_id, action, target, parameters))
        return self.consume_result


def approved(**over):
    base = dict(approval_id=APPROVAL, incident_id=INCIDENT, action=RecoveryAction.RESTART_CONTAINER,
                target=ServiceName.POSTGRES, parameters={}, risk="high", status=ApprovalDecision.APPROVED,
                approver="human", requested_at=datetime.now(timezone.utc), decided_at=datetime.now(timezone.utc),
                consumed_at=None)
    base.update(over)
    return ApprovalRecord(**base)


@pytest.fixture
def env(tmp_path):
    events = Events()
    docker = FakeDocker(events)
    gateway = FakeGateway(events, record=approved())
    ex = Executor(docker_ops=docker, gateway=gateway, audit_path=tmp_path / "audit.jsonl",
                  lock_path=tmp_path / "executor.lock", lock_timeout=2.0)
    return ex, docker, gateway, events, tmp_path


def refused(result, code):
    return result.get("ok") is False and result["error_code"] == code


# ---------------------------------------------------------------- low-risk actions
@pytest.mark.parametrize("target", ["banking-api", "payment-worker", "redis"])
def test_low_risk_restart_runs_without_approval(env, target):
    ex, docker, gateway, events, _ = env
    result = ex.execute_fix(INCIDENT, "restart_container", target, {})
    assert result["success"] is True and result["target"] == target
    assert events == [("restart", target)]                       # no approval service involved
    ExecutorResult.model_validate(result)                        # matches Member 1's contract exactly


def test_result_contract_fields(env):
    ex, *_ = env
    result = ex.execute_fix(INCIDENT, RecoveryAction.RESTART_CONTAINER, ServiceName.REDIS, {})
    assert set(result) == {"incident_id", "action", "target", "success", "message", "executed_at"}
    assert result["incident_id"] == INCIDENT and result["action"] == "restart_container"
    assert result["executed_at"].endswith("Z")


def test_restart_that_does_not_come_back_is_reported_as_failure(env):
    ex, docker, *_ = env
    docker.status = "exited"
    result = ex.execute_fix(INCIDENT, "restart_container", "redis", {})
    assert result["success"] is False and "exited" in result["message"]


def test_docker_error_is_reported_without_leaking_error_text(env):
    ex, docker, *_ = env
    docker.boom = True
    result = ex.execute_fix(INCIDENT, "restart_container", "redis", {})
    assert result["success"] is False and "hunter2" not in json.dumps(result)


# ---------------------------------------------------------------- default deny
@pytest.mark.parametrize("action,target,code", [
    ("delete_volume", "postgres", "UNKNOWN_ACTION"),
    ("restart_container; rm -rf /", "redis", "UNKNOWN_ACTION"),
    ("docker exec -it banking-api sh", "banking-api", "UNKNOWN_ACTION"),
    (None, "redis", "UNKNOWN_ACTION"),
    ("restart_container", "mysql", "UNKNOWN_TARGET"),
    ("restart_container", "banking-api && ls", "UNKNOWN_TARGET"),
    ("restart_container", None, "UNKNOWN_TARGET"),
    ("rollback_deployment", "postgres", "POLICY_DENIED"),
    ("rollback_deployment", "redis", "POLICY_DENIED"),
    ("update_approved_config", "payment-worker", "POLICY_DENIED"),
    ("update_approved_config", "redis", "POLICY_DENIED"),
])
def test_anything_not_in_the_policy_is_refused_and_touches_nothing(env, action, target, code):
    ex, docker, gateway, events, _ = env
    assert refused(ex.execute_fix(INCIDENT, action, target, {}), code)
    assert events == []


def test_bad_incident_id(env):
    ex, _, _, events, _ = env
    assert refused(ex.execute_fix("not-a-uuid", "restart_container", "redis", {}), "INVALID_INCIDENT_ID")
    assert events == []


# ---------------------------------------------------------------- parameters
@pytest.mark.parametrize("params", [{"force": True}, {"timeout": 0}, "x", ["a"], 5])
def test_restart_takes_no_parameters(env, params):
    ex, _, _, events, _ = env
    assert refused(ex.execute_fix(INCIDENT, "restart_container", "redis", params), "INVALID_PARAMETERS")
    assert events == []


def test_missing_parameters_means_empty(env):
    ex, *_ = env
    assert ex.execute_fix(INCIDENT, "restart_container", "redis", None)["success"] is True


@pytest.mark.parametrize("params,ok", [
    ({"key": "max_connections", "version": 1}, True),
    ({"key": "db.pool-size_2", "version": 12}, True),
    ({"key": "x"}, False),
    ({"version": 1}, False),
    ({"key": "x", "version": 1, "extra": 1}, False),
    ({"key": "x", "version": 0}, False),
    ({"key": "x", "version": -1}, False),
    ({"key": "x", "version": "1"}, False),
    ({"key": "x", "version": True}, False),
    ({"key": "x", "version": 1.5}, False),
    ({"key": "", "version": 1}, False),
    ({"key": "a b", "version": 1}, False),
    ({"key": "a;drop table", "version": 1}, False),
    ({"key": "../../etc", "version": 1}, False),
    ({"key": "k" * 101, "version": 1}, False),
])
def test_config_update_parameter_validation(params, ok):
    if ok:
        assert validate_parameters(RecoveryAction.UPDATE_APPROVED_CONFIG, params) == params
    else:
        with pytest.raises(ExecutorError) as e:
            validate_parameters(RecoveryAction.UPDATE_APPROVED_CONFIG, params)
        assert e.value.code == "INVALID_PARAMETERS"


# ---------------------------------------------------------------- approval gate
def test_high_risk_restart_needs_an_approval_id(env):
    ex, _, _, events, _ = env
    assert refused(ex.execute_fix(INCIDENT, "restart_container", "postgres", {}), "APPROVAL_REQUIRED")
    assert events == []


def test_approved_request_is_consumed_BEFORE_the_action_with_exact_arguments(env):
    ex, docker, gateway, events, _ = env
    result = ex.execute_fix(INCIDENT, "restart_container", "postgres", {}, approval_id=APPROVAL)
    assert result["success"] is True
    assert events == [("get_approval", APPROVAL), ("consume", APPROVAL), ("restart", "postgres")]
    assert gateway.consumed == [(APPROVAL, INCIDENT, "restart_container", "postgres", {})]


def test_approval_may_be_a_plain_dict_too(env):
    ex, docker, gateway, events, _ = env
    gateway.record = approved().model_dump(mode="json")
    assert ex.execute_fix(INCIDENT, "restart_container", "postgres", {}, APPROVAL)["success"] is True


@pytest.mark.parametrize("record,code", [
    (None, "APPROVAL_NOT_FOUND"),
    (approved(status=ApprovalDecision.PENDING), "APPROVAL_NOT_APPROVED"),
    (approved(status=ApprovalDecision.REJECTED), "APPROVAL_NOT_APPROVED"),
    (approved(status=ApprovalDecision.TIMED_OUT), "APPROVAL_NOT_APPROVED"),
    (approved(incident_id=str(uuid.uuid4())), "APPROVAL_MISMATCH"),
    (approved(action=RecoveryAction.ROLLBACK_DEPLOYMENT), "APPROVAL_MISMATCH"),
    (approved(target=ServiceName.BANKING_API), "APPROVAL_MISMATCH"),
    (approved(parameters={"force": True}), "APPROVAL_MISMATCH"),
    (approved(risk="low"), "APPROVAL_MISMATCH"),
    (approved(consumed_at=datetime.now(timezone.utc)), "APPROVAL_ALREADY_CONSUMED"),
    ({"status": "APPROVED"}, "APPROVAL_MISMATCH"),                      # malformed record
])
def test_every_bad_approval_blocks_the_action_and_is_not_consumed(env, record, code):
    ex, docker, gateway, events, _ = env
    gateway.record = record
    assert refused(ex.execute_fix(INCIDENT, "restart_container", "postgres", {}, APPROVAL), code)
    assert ("restart", "postgres") not in events and gateway.consumed == []


def test_an_approval_for_one_target_cannot_authorise_another(env, monkeypatch):
    """Approved for postgres (restart) -> cannot be reused to restart redis, even if redis needs approval too."""
    ex, docker, gateway, events, _ = env
    monkeypatch.setitem(policy_module.ACTION_POLICY, (RecoveryAction.RESTART_CONTAINER, ServiceName.REDIS),
                        {"risk": "high", "approval_required": True})
    gateway.record = approved(target=ServiceName.POSTGRES)
    assert refused(ex.execute_fix(INCIDENT, "restart_container", "redis", {}, APPROVAL), "APPROVAL_MISMATCH")
    assert gateway.consumed == [] and ("restart", "redis") not in events


def test_failed_consumption_means_nothing_runs(env):
    ex, docker, gateway, events, _ = env
    gateway.consume_result = False
    assert refused(ex.execute_fix(INCIDENT, "restart_container", "postgres", {}, APPROVAL), "APPROVAL_CONSUME_FAILED")
    assert ("restart", "postgres") not in events


def test_a_consumed_approval_cannot_be_used_twice(env):
    ex, docker, gateway, events, _ = env
    assert ex.execute_fix(INCIDENT, "restart_container", "postgres", {}, APPROVAL)["success"]
    gateway.consume_result = False                  # the real DB now refuses: consumed_at is set
    gateway.record = approved(consumed_at=datetime.now(timezone.utc))
    assert refused(ex.execute_fix(INCIDENT, "restart_container", "postgres", {}, APPROVAL), "APPROVAL_ALREADY_CONSUMED")
    assert events.count(("restart", "postgres")) == 1


def test_approval_stays_consumed_when_the_action_fails(env):
    ex, docker, gateway, events, _ = env
    docker.boom = True
    result = ex.execute_fix(INCIDENT, "restart_container", "postgres", {}, APPROVAL)
    assert result["success"] is False
    assert len(gateway.consumed) == 1               # never handed back; a retry needs a NEW approval


def test_gateway_failures_fail_closed(env):
    ex, docker, gateway, events, _ = env
    gateway.get_raises = True
    assert refused(ex.execute_fix(INCIDENT, "restart_container", "postgres", {}, APPROVAL), "APPROVAL_SERVICE_UNAVAILABLE")
    assert ("restart", "postgres") not in events


def test_default_gateway_fails_closed_when_member4_module_is_missing(tmp_path, monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "sentinel_database", None)       # makes the import fail
    ex = Executor(docker_ops=FakeDocker(Events()), audit_path=tmp_path / "a.jsonl", lock_path=tmp_path / "l")
    assert refused(ex.execute_fix(INCIDENT, "restart_container", "postgres", {}, APPROVAL), "APPROVAL_SERVICE_UNAVAILABLE")
    assert ex.ops.docker.events == []
    # ...but low-risk actions still work without the approval service
    assert ex.execute_fix(INCIDENT, "restart_container", "redis", {})["success"] is True


def test_unimplemented_action_does_not_burn_the_approval(env, monkeypatch):
    ex, docker, gateway, events, _ = env
    monkeypatch.delitem(action_registry.HANDLERS, RecoveryAction.ROLLBACK_DEPLOYMENT)
    gateway.record = approved(action=RecoveryAction.ROLLBACK_DEPLOYMENT, target=ServiceName.BANKING_API, risk="high")
    assert refused(ex.execute_fix(INCIDENT, "rollback_deployment", "banking-api", {}, APPROVAL), "NOT_IMPLEMENTED")
    assert gateway.consumed == [] and events == []


# ---------------------------------------------------------------- ONE policy, owned by Member 1
def test_executor_uses_member1s_policy_function_not_a_copy():
    assert permissions.get_action_policy is policy_module.get_action_policy


def test_policy_is_read_live_so_member1_remains_the_only_owner(env, monkeypatch):
    ex, docker, gateway, events, _ = env
    monkeypatch.delitem(policy_module.ACTION_POLICY, (RecoveryAction.RESTART_CONTAINER, ServiceName.REDIS))
    assert refused(ex.execute_fix(INCIDENT, "restart_container", "redis", {}), "POLICY_DENIED")
    monkeypatch.setitem(policy_module.ACTION_POLICY, (RecoveryAction.RESTART_CONTAINER, ServiceName.REDIS),
                        {"risk": "high", "approval_required": True})
    assert refused(ex.execute_fix(INCIDENT, "restart_container", "redis", {}), "APPROVAL_REQUIRED")


def test_policy_entry_without_approval_flag_fails_closed(env, monkeypatch):
    ex, *_ = env
    monkeypatch.setitem(policy_module.ACTION_POLICY, (RecoveryAction.RESTART_CONTAINER, ServiceName.REDIS), {"risk": "low"})
    assert refused(ex.execute_fix(INCIDENT, "restart_container", "redis", {}), "APPROVAL_REQUIRED")


def test_executor_folder_contains_no_second_policy_table():
    code = "\n".join(p.read_text() for p in Path(executor_module.__file__).parent.glob("*.py"))
    assert not re.search(r"ACTION_POLICY\s*=", code)
    assert not re.search(r"approval_required['\"]?\s*:\s*(True|False)", code)


# ---------------------------------------------------------------- serialisation
def test_actions_never_overlap_on_docker(tmp_path):
    events = Events()
    docker = FakeDocker(events, delay=0.05)
    ex = Executor(docker_ops=docker, gateway=FakeGateway(events), audit_path=tmp_path / "a", lock_path=tmp_path / "l", lock_timeout=5)
    threads = [threading.Thread(target=ex.execute_fix, args=(INCIDENT, "restart_container", t, {}))
               for t in ("redis", "banking-api", "payment-worker", "redis")]
    [t.start() for t in threads]; [t.join() for t in threads]
    assert docker.max_active == 1 and len(events) == 4


def wait_until_inside_action(events, event, seconds=10):
    """Block until another thread is really inside its Docker action (it holds the lock then).
    A fixed sleep is not reliable: on a slow or busy PC the thread can take much longer to get there."""
    deadline = time.monotonic() + seconds
    while event not in events and time.monotonic() < deadline:
        time.sleep(0.01)
    assert event in events, "the first executor never started its action"


def test_two_executors_in_different_processes_share_the_file_lock(tmp_path):
    events = Events()
    lock = tmp_path / "shared.lock"
    docker = FakeDocker(events, delay=0.3)
    a = Executor(docker_ops=docker, gateway=FakeGateway(events), audit_path=tmp_path / "a", lock_path=lock, lock_timeout=5)
    b = Executor(docker_ops=docker, gateway=FakeGateway(events), audit_path=tmp_path / "b", lock_path=lock, lock_timeout=0.1)
    t = threading.Thread(target=a.execute_fix, args=(INCIDENT, "restart_container", "redis", {}))
    t.start()
    wait_until_inside_action(events, ("restart", "redis"))
    result = b.execute_fix(INCIDENT, "restart_container", "banking-api", {})
    t.join()
    assert refused(result, "LOCK_TIMEOUT") and events == [("restart", "redis")]


def test_lock_timeout_does_not_consume_the_approval(tmp_path):
    events = Events()
    gateway = FakeGateway(events, record=approved())
    docker = FakeDocker(events, delay=0.4)
    ex = Executor(docker_ops=docker, gateway=gateway, audit_path=tmp_path / "a", lock_path=tmp_path / "l", lock_timeout=0.1)
    t = threading.Thread(target=ex.execute_fix, args=(INCIDENT, "restart_container", "redis", {}))
    t.start()
    wait_until_inside_action(events, ("restart", "redis"))
    assert refused(ex.execute_fix(INCIDENT, "restart_container", "postgres", {}, APPROVAL), "LOCK_TIMEOUT")
    t.join()
    assert gateway.consumed == []


# ---------------------------------------------------------------- audit + safety of the real Docker layer
def test_every_decision_is_audited_without_secrets(env):
    ex, docker, gateway, events, tmp = env
    ex.execute_fix(INCIDENT, "restart_container", "redis", {})
    ex.execute_fix(INCIDENT, "delete_volume", "postgres", {})
    ex.execute_fix(INCIDENT, "restart_container", "postgres", {"password": "hunter2"}, APPROVAL)
    lines = [json.loads(l) for l in (tmp / "audit.jsonl").read_text().splitlines()]
    assert [(l["outcome"], l["error_code"]) for l in lines] == [
        ("executed", None), ("refused", "UNKNOWN_ACTION"), ("refused", "INVALID_PARAMETERS")]
    assert "hunter2" not in json.dumps(lines)


def test_unexpected_internal_error_becomes_a_refusal_not_a_crash(env, monkeypatch):
    ex, *_ = env
    monkeypatch.setattr(executor_module, "authorize", lambda a, t: (_ for _ in ()).throw(KeyError("boom")))
    assert refused(ex.execute_fix(INCIDENT, "restart_container", "redis", {}), "EXECUTOR_ERROR")


def test_real_docker_layer_rejects_names_outside_the_four_services():
    with pytest.raises(ValueError):
        action_registry.DockerOps().restart("some-other-container")


def test_executor_source_has_no_shell_volume_or_delete_capability():
    folder = Path(executor_module.__file__).parent
    code = "\n".join(l for p in folder.glob("*.py") for l in p.read_text().splitlines() if not l.strip().startswith("#"))
    for pattern in (r"os\.system", r"shell\s*=\s*True", r"exec_run", r"\.remove\(", r"\.kill\(",
                    r"prune", r"volumes?\.", r"\bsqlite3\b", r"psycopg"):
        assert not re.search(pattern, code), pattern
    # a process may be started in exactly ONE file (compose_ops.py), which is tested separately
    users = [p.name for p in folder.glob("*.py") if re.search(r"^\s*import subprocess", p.read_text(), re.M)]
    assert users == ["compose_ops.py"]


def test_only_the_executor_registry_touches_docker_for_actions():
    folder = Path(executor_module.__file__).parent
    users = sorted(p.name for p in folder.glob("*.py") if re.search(r"^\s*import docker|^\s*from docker", p.read_text(), re.M))
    assert users == ["action_registry.py"]
