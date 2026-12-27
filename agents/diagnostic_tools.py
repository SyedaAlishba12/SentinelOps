"""Approved read-only diagnostic tools for the Diagnoser (Member 4).

The tools call Member 3's monitoring functions (monitor/monitoring.py) and
Member 4's own runbook and past-incident search. The Executor is never
reachable from here. Every result is redacted again and size-limited before
it is shown to the LLM.
"""

from __future__ import annotations

import importlib
import json
from typing import Any, Callable

from contracts.enums import ServiceName
from contracts.policy import DIAGNOSTIC_TOOLS
from llm.redaction import redact_obj, redact_secrets
from runbooks import search_runbook
from sentinel_database import search_past_incidents

MONITORING_MODULE = "monitor.monitoring"
MAX_OUTPUT_CHARS = 6000
RUNBOOK_RESULTS_FOR_LLM = 2

_SERVICES = ", ".join(s.value for s in ServiceName)

TOOL_SPECS: dict[str, dict] = {
    "get_service_logs": {
        "description": "Recent ordinary logs of one service.",
        "arguments": f'{{"service": one of [{_SERVICES}]}}',
    },
    "fetch_metrics": {
        "description": "Observed measurements (CPU, memory, latency, error rate) of one service.",
        "arguments": f'{{"service": one of [{_SERVICES}]}}',
    },
    "inspect_container": {
        "description": "Container state and metadata of one service (status, exit code, image, restarts).",
        "arguments": f'{{"service": one of [{_SERVICES}]}}',
    },
    "inspect_configuration": {
        "description": "Redacted active configuration and its version history. Optional key must be a configuration setting name (for example, request_concurrency_limit), never a service name such as banking-api or postgres. Omit key to inspect all settings.",
        "arguments": '{"key": optional configuration setting name, not a service name}',
    },
    "run_health_check": {
        "description": "Deterministic health check of one service.",
        "arguments": f'{{"service": one of [{_SERVICES}]}}',
    },
    "search_runbook": {
        "description": "Search the runbooks by symptom or keywords (not by a failure label).",
        "arguments": '{"query": "free-text symptoms, e.g. high latency database"}',
    },
    "search_past_incidents": {
        "description": "Earlier incidents with their diagnoses and which recovery actions worked or failed.",
        "arguments": f'{{"query": "free text", "service": optional one of [{_SERVICES}]}}',
    },
}

# Neutral wording for investigation_history; built from what really ran.
HISTORY_LABELS = {
    "get_service_logs": "Reviewed logs",
    "fetch_metrics": "Checked metrics",
    "inspect_container": "Checked container",
    "inspect_configuration": "Inspected configuration",
    "run_health_check": "Checked health",
    "search_runbook": "Searched runbooks",
    "search_past_incidents": "Searched past incidents",
}

_MONITORING_TOOLS = {
    "get_service_logs",
    "fetch_metrics",
    "inspect_container",
    "inspect_configuration",
    "run_health_check",
}


class ToolArgumentError(ValueError):
    pass


def _service_argument(arguments: dict) -> str:
    raw = arguments.get("service")
    if not isinstance(raw, str) or not raw.strip():
        raise ToolArgumentError(f"'service' is required and must be one of [{_SERVICES}].")
    value = raw.strip().lower().replace("_", "-")
    try:
        return ServiceName(value).value
    except ValueError:
        raise ToolArgumentError(f"Unknown service {raw!r}. Use one of [{_SERVICES}].") from None


def _query_argument(arguments: dict) -> str:
    """The search text, tolerating the other names a model may use for it."""
    for name in ("query", "keywords", "symptoms", "text", "q"):
        value = arguments.get(name)
        if isinstance(value, (list, tuple)):
            value = " ".join(str(v) for v in value)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


class DiagnosticToolbox:
    """Executes approved read-only tools for one incident."""

    def __init__(
        self,
        incident_id: str | None = None,
        monitoring: dict[str, Callable[..., dict]] | None = None,
        max_output_chars: int = MAX_OUTPUT_CHARS,
    ) -> None:
        self.incident_id = incident_id
        self._monitoring = monitoring or {}
        self.max_output_chars = max_output_chars

    def describe(self) -> str:
        return "\n".join(
            f"- {name}: {spec['description']} Arguments: {spec['arguments']}"
            for name, spec in TOOL_SPECS.items()
        )

    def history_label(self, tool: str, arguments: dict) -> str:
        label = HISTORY_LABELS.get(tool, tool)
        detail = arguments.get("service") or arguments.get("key") or arguments.get("query")
        return f"{label} ({detail})" if detail else label

    def call(self, tool: Any, arguments: Any) -> tuple[bool, str]:
        """Run one tool. Returns (succeeded, redacted JSON text for the LLM)."""
        arguments = arguments if isinstance(arguments, dict) else {}
        try:
            if tool not in DIAGNOSTIC_TOOLS or tool not in TOOL_SPECS:
                raise ToolArgumentError(f"{tool!r} is not an approved read-only diagnostic tool.")
            result = self._dispatch(tool, arguments)
            ok = not (isinstance(result, dict) and result.get("ok") is False)
            payload = {"ok": ok, "result": result}
        except ToolArgumentError as exc:
            ok, payload = False, {"ok": False, "error": str(exc)}
        except Exception as exc:  # a tool must never crash the investigation
            ok, payload = False, {"ok": False, "error": f"{type(exc).__name__} while running {tool}"}
        return ok, self._finish(payload)

    # ------------------------------------------------------------------

    def _dispatch(self, tool: str, arguments: dict) -> Any:
        if tool in _MONITORING_TOOLS:
            function = self._monitoring_function(tool)
            if tool == "inspect_configuration":
                key = arguments.get("key")
                if key is not None and not isinstance(key, str):
                    raise ToolArgumentError("'key' must be a string if given.")
                return function(key) if key else function()
            return function(_service_argument(arguments))

        if tool == "search_runbook":
            query = _query_argument(arguments)
            if not query:
                raise ToolArgumentError("'query' is required: describe the symptoms in words.")
            found = search_runbook(query, top_k=RUNBOOK_RESULTS_FOR_LLM)
            if found.get("ok"):
                keep = ("id", "title", "root_cause", "description", "symptoms", "possible_causes",
                        "evidence_to_inspect", "suggested_recovery", "score")
                found["results"] = [{k: r[k] for k in keep if k in r} for r in found["results"]]
            return found

        # search_past_incidents
        query = _query_argument(arguments)
        service = arguments.get("service")
        if service is not None:
            service = _service_argument({"service": service})
        return search_past_incidents(
            query=query,
            service=service,
            limit=3,
            exclude_incident_id=self.incident_id,
        )

    def _monitoring_function(self, name: str) -> Callable[..., dict]:
        if name in self._monitoring:
            return self._monitoring[name]
        try:
            module = importlib.import_module(MONITORING_MODULE)
            function = getattr(module, name)
        except (ImportError, AttributeError):
            raise ToolArgumentError(
                f"{name} is not available yet (the monitoring module is not connected)."
            ) from None
        return function

    def _finish(self, payload: dict) -> str:
        cleaned = redact_obj(payload)
        text = redact_secrets(json.dumps(cleaned, default=str, ensure_ascii=False))
        if len(text) > self.max_output_chars:
            text = text[: self.max_output_chars] + " ...[output truncated]"
        return text
