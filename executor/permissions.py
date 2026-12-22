"""Permission checks for the Executor (Member 3).

The recovery policy is Member 1's single authoritative table in contracts/policy.py. It is
IMPORTED here and read live on every call - this module never keeps a copy, so there is no
second, separately editable policy. Default deny: anything the table does not list is refused.
"""
from __future__ import annotations

import re

from contracts.enums import RecoveryAction, ServiceName
from contracts.policy import get_action_policy  # the ONLY source of recovery policy

_CONFIG_KEY = re.compile(r"[A-Za-z0-9_.\-]{1,100}")


class ExecutorError(Exception):
    """A refusal. The action did NOT run."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def authorize(action, target) -> tuple[RecoveryAction, ServiceName, dict]:
    """Return (action, target, policy) or raise ExecutorError. Default deny."""
    try:
        act = RecoveryAction(action)
    except (ValueError, TypeError):
        raise ExecutorError("UNKNOWN_ACTION", "Not an allowlisted recovery action.") from None
    try:
        tgt = ServiceName(target)
    except (ValueError, TypeError):
        raise ExecutorError("UNKNOWN_TARGET", "Not a known service.") from None
    policy = get_action_policy(act, tgt)
    if policy is None:
        raise ExecutorError("POLICY_DENIED", f"{act.value} on {tgt.value} is not allowed by the recovery policy.")
    return act, tgt, policy


def approval_required(policy: dict) -> bool:
    """Fail closed: a policy entry that does not say otherwise needs approval."""
    return policy.get("approval_required", True) is not False


# ---------------------------------------------------------------- parameter validation
def _require_empty(parameters: dict) -> None:
    if parameters:
        raise ExecutorError("INVALID_PARAMETERS", "This action takes no parameters.")


def _validate_config_update(parameters: dict) -> None:
    if set(parameters) != {"key", "version"}:
        raise ExecutorError("INVALID_PARAMETERS", "Expected exactly the parameters: key, version.")
    key, version = parameters["key"], parameters["version"]
    if not isinstance(key, str) or not _CONFIG_KEY.fullmatch(key):
        raise ExecutorError("INVALID_PARAMETERS", "key must be 1-100 letters, digits, '_', '-' or '.'.")
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise ExecutorError("INVALID_PARAMETERS", "version must be a whole number >= 1.")
    # Step 7: the key/version is additionally checked against Member 2's configuration allowlist.


PARAMETER_VALIDATORS = {
    RecoveryAction.RESTART_CONTAINER: _require_empty,
    RecoveryAction.ROLLBACK_DEPLOYMENT: _require_empty,
    RecoveryAction.UPDATE_APPROVED_CONFIG: _validate_config_update,
}


def validate_parameters(action: RecoveryAction, parameters) -> dict:
    if parameters is None:
        parameters = {}
    if not isinstance(parameters, dict):
        raise ExecutorError("INVALID_PARAMETERS", "parameters must be a dictionary.")
    PARAMETER_VALIDATORS[action](parameters)
    return dict(parameters)
