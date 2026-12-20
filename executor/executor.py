"""Guarded Executor (Member 3): the only component that changes the running system.

    execute_fix(incident_id, action, target, parameters, approval_id=None) -> dict

Returns
  * the ExecutorResult contract  {incident_id, action, target, success, message, executed_at}
    when the action actually ran (success may still be False), or
  * {"ok": False, "error_code": ..., "message": ...}  when it was REFUSED and nothing ran.
The Executor result only says whether the action ran. Recovery is confirmed separately by the
deterministic health checks - never here and never by an AI agent.

Order of checks (each can refuse; nothing before the last step has any side effect):
  1 incident id is a UUID            2 action + target allowed by contracts/policy.py (default deny)
  3 parameters valid                 4 action is implemented + prechecks (e.g. config allowlist,
                                       known-good image exists) - BEFORE any approval is touched
  5 take the lock (one action on Docker at a time)
  6 if the policy requires approval: get_approval -> verify incident/status/action/target/
    exact parameters/not consumed/risk -> consume_approval IMMEDIATELY before acting
  7 perform the action
A consumed approval stays consumed even if the action fails; a retry needs a NEW approval.
"""
from __future__ import annotations

import json
import os
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from contracts.enums import ApprovalDecision, RecoveryAction, ServiceName
from contracts.schemas import ExecutorResult
from executor.action_registry import HANDLERS, PRECHECKS, DockerOps, Ops
from executor.compose_ops import ComposeOps
from executor.config_service import ConfigService
from executor.permissions import ExecutorError, approval_required, authorize, validate_parameters

try:                                    # cross-process lock; optional (pip install filelock)
    from filelock import FileLock, Timeout as FileLockTimeout
except ImportError:                     # pragma: no cover
    FileLock = None
    FileLockTimeout = Exception

DEFAULT_AUDIT_PATH = Path("data") / "executor_audit.jsonl"
DEFAULT_LOCK_PATH = Path("data") / "executor.lock"


def _err(code: str, message: str) -> dict:
    return {"ok": False, "error_code": code, "message": message}


def _value(x):
    return x.value if hasattr(x, "value") else x


def _field(record, name):
    return record[name] if isinstance(record, dict) else getattr(record, name)


class Member4ApprovalGateway:
    """Member 4's get_approval / consume_approval (sentinel_database/db.py). Fails CLOSED:
    if the module cannot be imported, no approval can be verified and nothing high-risk runs."""

    def _db(self):
        try:
            from sentinel_database import db
        except ImportError:
            raise ExecutorError("APPROVAL_SERVICE_UNAVAILABLE", "Approval service is not available.") from None
        return db

    def get_approval(self, approval_id: str):
        return self._db().get_approval(approval_id)

    def consume_approval(self, approval_id, incident_id, action, target, parameters):
        # Returned RAW on purpose: Member 4's functions return {"ok": False, ...} on errors instead
        # of raising, and such a dict is truthy. The Executor accepts only a literal True.
        return self._db().consume_approval(approval_id, incident_id, action, target, parameters)


class Executor:
    def __init__(self, docker_ops=None, gateway=None, audit_path=DEFAULT_AUDIT_PATH,
                 lock_path=DEFAULT_LOCK_PATH, lock_timeout: float = 60.0,
                 compose_ops=None, config_service=None):
        self.ops = Ops(docker_ops or DockerOps(), compose_ops or ComposeOps(), config_service or ConfigService())
        self.gateway = gateway or Member4ApprovalGateway()
        self.audit_path = Path(audit_path)
        self.lock_timeout = lock_timeout
        self._thread_lock = threading.Lock()
        self._file_lock = FileLock(str(lock_path)) if FileLock else None
        if self._file_lock:
            Path(lock_path).parent.mkdir(parents=True, exist_ok=True)

    # -- public -------------------------------------------------------
    def execute_fix(self, incident_id: str, action: str, target: str, parameters: dict,
                    approval_id: str | None = None) -> dict:
        try:
            result = self._execute(incident_id, action, target, parameters, approval_id)
        except ExecutorError as exc:
            self._audit(incident_id, action, target, approval_id, "refused", exc.code)
            return _err(exc.code, exc.message)
        except Exception as exc:                  # never crash the Supervisor; never leak details
            self._audit(incident_id, action, target, approval_id, "error", type(exc).__name__)
            return _err("EXECUTOR_ERROR", "Unexpected Executor error; nothing further was done.")
        self._audit(incident_id, action, target, approval_id,
                    "executed" if result["success"] else "failed", None)
        return result

    # -- internals ----------------------------------------------------
    def _execute(self, incident_id, action, target, parameters, approval_id) -> dict:
        try:
            incident = UUID(str(incident_id))
        except ValueError:
            raise ExecutorError("INVALID_INCIDENT_ID", "incident_id must be a UUID.") from None
        act, tgt, policy = authorize(action, target)
        params = validate_parameters(act, parameters)
        handler = HANDLERS.get(act)
        if handler is None:                       # checked BEFORE any approval is consumed
            raise ExecutorError("NOT_IMPLEMENTED", f"{act.value} is not available yet.")
        precheck = PRECHECKS.get(act)
        if precheck:
            precheck(tgt, params, self.ops)       # read-only; refusing here burns no approval

        with self._exclusive():
            if approval_required(policy):
                self._verify_and_consume(approval_id, incident, act, tgt, params, policy)
            try:
                success, message = handler(tgt, params, self.ops)
            except Exception as exc:              # never leak raw error text (may hold secrets)
                success, message = False, f"Action failed ({type(exc).__name__})"
            executed_at = datetime.now(timezone.utc)

        return ExecutorResult(incident_id=incident, action=act, target=tgt, success=success,
                              message=message, executed_at=executed_at).model_dump(mode="json")

    def _verify_and_consume(self, approval_id, incident: UUID, act: RecoveryAction, tgt: ServiceName,
                            params: dict, policy: dict) -> None:
        if not approval_id:
            raise ExecutorError("APPROVAL_REQUIRED", "This action needs an approved approval_id.")
        try:
            record = self.gateway.get_approval(str(approval_id))
        except ExecutorError:
            raise
        except Exception:
            raise ExecutorError("APPROVAL_SERVICE_UNAVAILABLE", "Approval could not be verified.") from None
        if record is None:
            raise ExecutorError("APPROVAL_NOT_FOUND", "No such approval.")
        if isinstance(record, dict) and record.get("ok") is False:     # Member 4's error format
            raise ExecutorError("APPROVAL_SERVICE_UNAVAILABLE", "Approval could not be verified.")

        try:
            checks = (
                (str(_field(record, "incident_id")).lower() == str(incident).lower(), "incident"),
                (_value(_field(record, "action")) == act.value, "action"),
                (_value(_field(record, "target")) == tgt.value, "target"),
                (dict(_field(record, "parameters") or {}) == params, "parameters"),
                (str(_field(record, "risk")).lower() == str(policy.get("risk")).lower(), "risk"),
            )
            status = _value(_field(record, "status"))
            consumed_at = _field(record, "consumed_at")
        except (AttributeError, KeyError, TypeError, ValueError):
            raise ExecutorError("APPROVAL_MISMATCH", "Approval record is malformed.") from None
        if status != ApprovalDecision.APPROVED.value:
            raise ExecutorError("APPROVAL_NOT_APPROVED", f"Approval status is {status}, not APPROVED.")
        for ok, what in checks:
            if not ok:
                raise ExecutorError("APPROVAL_MISMATCH", f"Approval does not match the requested {what}.")
        if consumed_at is not None:
            raise ExecutorError("APPROVAL_ALREADY_CONSUMED", "This approval was already used.")

        try:
            consumed = self.gateway.consume_approval(str(approval_id), str(incident), act.value, tgt.value, params)
        except ExecutorError:
            raise
        except Exception:
            raise ExecutorError("APPROVAL_SERVICE_UNAVAILABLE", "Approval could not be consumed.") from None
        if consumed is not True:                  # NOT truthiness: an error dict must never pass
            raise ExecutorError("APPROVAL_CONSUME_FAILED", "Approval could not be consumed; nothing was executed.")

    @contextmanager
    def _exclusive(self):
        """One recovery action on Docker at a time - across threads AND processes."""
        started = time.monotonic()
        if not self._thread_lock.acquire(timeout=self.lock_timeout):
            raise ExecutorError("LOCK_TIMEOUT", "Another recovery action is running; try again.")
        try:
            if self._file_lock:
                remaining = max(0.0, self.lock_timeout - (time.monotonic() - started))
                try:
                    self._file_lock.acquire(timeout=remaining)
                except FileLockTimeout:
                    raise ExecutorError("LOCK_TIMEOUT", "Another recovery action is running; try again.") from None
                try:
                    yield
                finally:
                    self._file_lock.release()
            else:
                yield
        finally:
            self._thread_lock.release()

    def _audit(self, incident_id, action, target, approval_id, outcome, code) -> None:
        """Every decision is recorded (no parameter values, no secrets)."""
        try:
            self.audit_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.audit_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "timestamp": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                    "incident_id": str(incident_id), "action": str(_value(action)), "target": str(_value(target)),
                    "approval_id": str(approval_id) if approval_id else None,
                    "outcome": outcome, "error_code": code}) + "\n")
        except OSError:
            pass                                   # auditing must never change the outcome


_default: Executor | None = None


def execute_fix(incident_id: str, action: str, target: str, parameters: dict,
                approval_id: str | None = None) -> dict:
    """Interface contract used by Member 1's Supervisor."""
    global _default
    if _default is None:
        _default = Executor()
    return _default.execute_fix(incident_id, action, target, parameters, approval_id)
