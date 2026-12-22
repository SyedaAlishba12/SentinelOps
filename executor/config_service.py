"""Bridge to Member 2's configuration versioning (Member 3).

The Executor is allowed to call Member 2's restricted restore function ONLY through the approved
recovery action update_approved_config, and ONLY after: policy check -> parameter validation ->
allowlist check (this file, before any approval is consumed) -> approval verified and consumed.

Interface needed from Member 2 (module path: monitor/env.py CONFIG_MODULE - she must confirm it):

    validate_config_change(key: str, version: int) -> dict
        {"ok": True}  if `key` is on her configuration allowlist AND `version` is a restorable
        version of it; otherwise {"ok": False, "error_code": "...", "message": "..."}.
        It must NOT reveal which version is the "correct" one.
    restore_config_version(key: str, version: int) -> dict
        {"ok": True, ...} on success, {"ok": False, "error_code": ..., "message": ...} otherwise.
        (Already specified in the project document.)

Anything else - module missing, function missing, odd return value - FAILS CLOSED.
"""
from __future__ import annotations

import importlib

from executor.permissions import ExecutorError
from monitor.env import CONFIG_MODULE          # single place that names Member 2's module


def _ok(result) -> bool:
    return isinstance(result, dict) and result.get("ok") is True


class ConfigService:
    def _module(self):
        from monitor import env

        env.ensure_host_database_url()          # host-side import must reach Postgres via localhost
        try:
            return importlib.import_module(CONFIG_MODULE)
        except ImportError:
            raise ExecutorError("CONFIG_SERVICE_UNAVAILABLE", "Configuration service is not available.") from None

    def validate(self, key: str, version: int) -> None:
        try:
            result = self._module().validate_config_change(key, version)
        except ExecutorError:
            raise
        except Exception:
            raise ExecutorError("CONFIG_SERVICE_UNAVAILABLE", "Configuration could not be validated.") from None
        if not _ok(result):
            code = result.get("error_code", "NOT_ALLOWED") if isinstance(result, dict) else "NOT_ALLOWED"
            raise ExecutorError("CONFIG_NOT_ALLOWED", f"Configuration change refused by the allowlist ({code}).")

    def restore(self, key: str, version: int) -> tuple[bool, str]:
        result = self._module().restore_config_version(key, version)
        if _ok(result):
            return True, f"Configuration {key} restored to version {version}"
        code = result.get("error_code", "UNKNOWN") if isinstance(result, dict) else "UNKNOWN"
        return False, f"Configuration restore failed ({code})"
