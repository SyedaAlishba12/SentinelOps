"""Adapters that let the one experiment loop drive Manual, Baseline and SentinelOps (Member 3).

An adapter hides how an approach reacts to an incident. The runner only needs:
    approach                         "Manual" | "Baseline" | "SentinelOps"
    start_incident(alert)            begin handling a NEW incident (must return quickly)
    note_update(alert)               a dependent symptom was attached to an existing incident
    status(incident_id)              "running" | "finished" | "escalated" | "failed"
    collect(incident_id) -> dict     what the approach recorded (diagnosis time, root cause, ...)
    busy()                           True while the approach could still act
    shutdown()                       the run is over

Both automated approaches go through Member 1's one entry point, documented in
docs/supervisor_interfaces.md as  run_incident_workflow(alert: Alert, approach="agentic" | "baseline").
Its module path is not fixed yet, so it is loaded from SENTINELOPS_WORKFLOW_ENTRY
("package.module:function"), with a short list of likely defaults; the harness refuses to start if
none can be imported. BASELINE_ENTRY can name a different function for the baseline if needed.
What the approaches recorded is read from Member 4's database (sentinel_database.db).
"""
from __future__ import annotations

import importlib
import os
import re
import threading
from datetime import datetime, timezone
from enum import Enum
from typing import Callable

ENTRY_PATTERN = re.compile(r"[A-Za-z_][\w.]*:[A-Za-z_]\w*")
WORKFLOW_ENV, BASELINE_ENV = "SENTINELOPS_WORKFLOW_ENTRY", "BASELINE_ENTRY"
WORKFLOW_DEFAULTS = ("supervisor.workflow:run_incident_workflow", "supervisor.graph:run_incident_workflow",
                     "supervisor:run_incident_workflow")
BASELINE_DEFAULTS = WORKFLOW_DEFAULTS
WORKFLOW_APPROACH = {"SentinelOps": "agentic", "Baseline": "baseline"}      # the Supervisor's own names
MANUAL_ACTIONS = ("restart_container", "rollback_deployment", "update_approved_config", "none")


class ApproachUnavailable(Exception):
    pass


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def load_entry(env_name: str, defaults: tuple[str, ...], environ=os.environ) -> Callable:
    """Import 'module:function' from the environment variable, or the first default that exists."""
    explicit = environ.get(env_name)
    candidates = (explicit,) if explicit else defaults
    for spec in candidates:
        if not ENTRY_PATTERN.fullmatch(spec or ""):
            raise ApproachUnavailable(f"{env_name} must look like package.module:function")
        module_name, function_name = spec.split(":")
        try:
            function = getattr(importlib.import_module(module_name), function_name, None)
        except ImportError:
            continue
        if callable(function):
            return function
    raise ApproachUnavailable(f"No entry point found. Set {env_name}=package.module:function")


# ---------------------------------------------------------------- reading Member 4's records
def _plain(value):
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    if isinstance(value, Enum):
        return value.value
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


def _ts(value):
    """ISO-8601 UTC text with milliseconds and 'Z' (Member 4's database returns '+00:00' text)."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return value
    return _plain(value)


def _get(obj, name):
    """Value of a dict key or attribute, made plain (ISO text, enum value); None if absent."""
    if obj is None:
        return None
    value = obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)
    return _plain(value)


TERMINAL = {"RESOLVED": "finished", "ESCALATED": "escalated", "FAILED": "failed"}


class Member4Records:
    """Reads one incident's records through Member 4's database module (sentinel_database.db).

    Where each CSV fact comes from (see docs/member4_interfaces.md on her branch):
      diagnosis_completed_timestamp / root_cause_predicted   the LAST diagnoser log that holds a diagnosis
      tool_call_count      sum over the diagnoser logs: metrics.tool_calls when she stores it, otherwise the
                           number of entries in the diagnosis' investigation_history
      action_proposed      the LAST remediator proposal (Baseline: the last approval request)
      retry_count          extra diagnosis attempts + extra proposals after the first
      escalated / escalation_timestamp   get_escalation_details, or incident status ESCALATED
      approvals            list_approvals (requested_at / decided_at / status)
    Anything not found stays null and is named in `notes`; nothing is invented.
    """
    MODULE = "sentinel_database.db"

    def __init__(self, db=None):
        self._db = db

    def _module(self):
        if self._db is None:
            try:
                self._db = importlib.import_module(self.MODULE)
            except ImportError:
                raise ApproachUnavailable(f"{self.MODULE} is not importable") from None
        return self._db

    def _call(self, name: str, *args):
        function = getattr(self._module(), name, None)
        if not callable(function):
            return None
        result = function(*args)
        return None if isinstance(result, dict) and result.get("ok") is False else result

    def status(self, incident_id: str) -> str | None:
        """The incident's workflow status (IncidentStatus value) or None if it is not stored."""
        return _get(self._call("get_incident", incident_id), "status")

    def facts(self, incident_id: str, expect_diagnosis: bool = True) -> dict:
        out: dict = {"notes": []}
        incident = self._call("get_incident", incident_id)
        if incident is None:
            out["notes"].append("incident record not found in the approach's database")
        logs = self._call("list_agent_logs", incident_id) or []
        approvals = self._call("list_approvals", incident_id) or []

        diagnoses = [(l, l["response"]) for l in logs if l.get("agent_name") == "diagnoser"
                     and isinstance(l.get("response"), dict) and "root_cause" in l["response"]]
        proposals = [l["response"] for l in logs if l.get("agent_name") == "remediator"
                     and isinstance(l.get("response"), dict) and "action" in l["response"]]
        failures = [l["response"]["error_code"] for l in logs if isinstance(l.get("response"), dict)
                    and "error_code" in l["response"]]
        if diagnoses:
            last_log, last = diagnoses[-1]
            out["diagnosis_completed_timestamp"] = _ts(last_log.get("timestamp"))
            out["root_cause_predicted"] = _plain(last.get("root_cause"))
            out["tool_call_count"] = sum(self._tool_calls(r) for _, r in diagnoses)
        elif expect_diagnosis and incident is not None:
            out["notes"].append("no diagnosis was recorded by the approach")
        if failures:
            out["notes"].append("agent error(s) recorded: " + ", ".join(sorted(set(map(str, failures)))))
        if proposals:
            out["action_proposed"] = _plain(proposals[-1].get("action"))
        elif approvals:
            out["action_proposed"] = _get(approvals[-1], "action")
        attempts = max(len(proposals), len(approvals))
        out["retry_count"] = max(0, len(diagnoses) - 1) + max(0, attempts - 1)

        escalation = self._call("get_escalation_details", incident_id)
        status = _get(incident, "status")
        if escalation:
            out["escalated"] = True
            out["escalation_timestamp"] = _ts(_get(escalation, "created_at"))
        elif status == "ESCALATED":
            out["escalated"] = True
            out["escalation_timestamp"] = _ts(_get(incident, "resolved_at"))
        out["approvals"] = [{"approval_id": _get(a, "approval_id"), "requested_at": _ts(_get(a, "requested_at")),
                             "decided_at": _ts(_get(a, "decided_at")), "status": _get(a, "status")} for a in approvals]
        return out

    @staticmethod
    def _tool_calls(diagnosis: dict) -> int:
        metrics = diagnosis.get("metrics")
        if isinstance(metrics, dict) and isinstance(metrics.get("tool_calls"), int):
            return metrics["tool_calls"]
        history = diagnosis.get("investigation_history")
        return len(history) if isinstance(history, list) else 0


# ---------------------------------------------------------------- Baseline and SentinelOps
def _alert_object(alert: dict):
    """The shared contract object (contracts.schemas.Alert) the Supervisor expects."""
    from contracts.schemas import Alert
    return Alert.model_validate(alert)


class WorkflowAdapter:
    """Runs Member 1's run_incident_workflow(alert, approach=...) on a worker thread per incident."""

    def __init__(self, approach: str, entry: Callable[..., object], records=None, to_alert=None):
        self.approach, self.entry, self.records = approach, entry, records
        self.workflow_approach = WORKFLOW_APPROACH.get(approach, approach.lower())
        self._to_alert = to_alert or _alert_object
        self._threads: dict[str, threading.Thread] = {}
        self._errors: dict[str, str] = {}
        self._returned: dict[str, object] = {}
        self._finished_at: dict[str, str] = {}
        self._closed = False

    def begin_run(self) -> None:
        """Reopen the adapter for the next experiment run."""
        self._closed = False

    def start_incident(self, alert: dict) -> None:
        incident_id = alert["incident_id"]
        if self._closed or incident_id in self._threads:
            return

        def work() -> None:
            try:
                self._returned[incident_id] = self.entry(self._to_alert(alert), approach=self.workflow_approach)
            except Exception as exc:                      # type only: the message could contain anything
                self._errors[incident_id] = type(exc).__name__
            finally:
                self._finished_at[incident_id] = _ts(datetime.now(timezone.utc))

        thread = threading.Thread(target=work, name=f"incident-{incident_id[:8]}", daemon=True)
        self._threads[incident_id] = thread
        thread.start()

    def note_update(self, alert: dict) -> None:
        return None          # an attached symptom updates the existing incident; it starts no second workflow

    def status(self, incident_id: str) -> str:
        thread = self._threads.get(incident_id)
        if thread is None:
            return "failed"
        if thread.is_alive():
            return "running"
        if incident_id in self._errors:
            return "failed"

        returned = self._returned.get(incident_id)
        stored = returned.get("status") if isinstance(returned, dict) else None
        stored_value = str(getattr(stored, "value", stored))

        # A failed workflow must not be reported as finished.
        # Preserve terminal outcomes such as ESCALATED.
        if isinstance(returned, dict) and returned.get("ok") is False:
            return TERMINAL.get(stored_value, "failed")

        # Prefer the workflow's final status over a possibly stale DB status.
        if stored_value not in TERMINAL and self.records:
            try:
                stored = self.records.status(incident_id) or stored
            except Exception:
                pass

        if stored is None:
            return "finished"

        return TERMINAL.get(str(getattr(stored, "value", stored)), "running")

    def collect(self, incident_id: str) -> dict:
        out: dict = {"notes": []}
        if self.records:
            try:
                out = self.records.facts(incident_id, expect_diagnosis=self.approach == "SentinelOps")
            except ApproachUnavailable as exc:
                out["notes"].append(str(exc))

        returned = self._returned.get(incident_id)

        if isinstance(returned, dict):
            returned_status = str(
                getattr(returned.get("status"), "value", returned.get("status"))
            )

            if returned_status == "ESCALATED":
                out["escalated"] = True

            # Report the error code only; never expose the returned message.
            if returned.get("ok") is False:
                error_code = returned.get("error_code") or "WORKFLOW_FAILED"
                note = f"workflow returned an error ({error_code})"
                out.setdefault("notes", [])
                if note not in out["notes"]:
                    out["notes"].append(note)

        if out.get("escalated") and not out.get("escalation_timestamp") and incident_id in self._finished_at:
            out["escalation_timestamp"] = self._finished_at[incident_id]        # no stored time: when the workflow ended

        if incident_id in self._errors:
            out.setdefault("notes", []).append(f"the approach stopped with an error ({self._errors[incident_id]})")

        return out

    def busy(self) -> bool:
        return any(t.is_alive() for t in self._threads.values())

    def shutdown(self) -> None:
        self._closed = True


# ---------------------------------------------------------------- Manual
class StdConsole:
    def say(self, text: str) -> None:
        print(text, flush=True)

    def ask(self, prompt: str) -> str:
        return input(prompt)


class ManualAdapter:
    """A teammate investigates and acts; the harness only records what they report.

    The operator uses the same Executor, fixed policy, approval gate and health checks as the
    automated approaches (see docs). The harness never tells them the scenario.
    """
    approach = "Manual"

    def __init__(self, console=None, records=None, valid_root_causes: set[str] | None = None,
                 now: Callable[[], str] = _iso_now):
        self.console, self.records, self._now = console or StdConsole(), records, now
        if valid_root_causes is None:
            from contracts.enums import RootCause
            valid_root_causes = {r.value for r in RootCause}
        self.valid = valid_root_causes
        self._sessions: dict[str, dict] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._closed = False

    def begin_run(self) -> None:
        """Reopen the adapter for the next experiment run."""
        self._closed = False

    def start_incident(self, alert: dict) -> None:
        incident_id = alert["incident_id"]
        if self._closed or incident_id in self._sessions:
            return
        self._sessions[incident_id] = {"done": False, "facts": {"notes": []}}
        thread = threading.Thread(target=self._session, args=(alert,), daemon=True, name=f"manual-{incident_id[:8]}")
        self._threads[incident_id] = thread
        thread.start()

    def note_update(self, alert: dict) -> None:
        self.console.say(f"[update] dependent symptom on {alert.get('service')}: {alert.get('alert_type')}")

    def _session(self, alert: dict) -> None:
        facts = self._sessions[alert["incident_id"]]["facts"]
        c = self.console
        c.say(f"\n=== INCIDENT {alert['incident_id']} ===")
        for key in ("service", "alert_type", "severity", "description", "observed_measurements",
                    "recent_deployment", "timestamp"):
            c.say(f"  {key}: {alert.get(key)}")
        c.say("Investigate with the same monitoring tools as the other approaches (redacted logs, metrics, "
              "container info, configuration history, health checks).")
        cause = ""
        while cause not in self.valid and not self._closed:
            cause = c.ask(f"Root cause you identified {sorted(self.valid)}: ").strip().upper()
        if self._closed:
            return
        facts["diagnosis_completed_timestamp"], facts["root_cause_predicted"] = self._now(), cause
        action = ""
        while action not in MANUAL_ACTIONS and not self._closed:
            action = c.ask(f"Recovery action you will request {list(MANUAL_ACTIONS)}: ").strip().lower()
        if self._closed:
            return
        facts["action_proposed"] = None if action == "none" else action
        c.say("Carry it out with the Executor (python -m executor ...) and the approval gate. "
              "Type 'done' when you have finished, or 'escalate' to escalate.")
        answer = ""
        while answer not in ("done", "escalate") and not self._closed:
            answer = c.ask("done / escalate: ").strip().lower()
        if answer == "escalate" and not self._closed:
            facts["escalated"], facts["escalation_timestamp"] = True, self._now()
        self._sessions[alert["incident_id"]]["done"] = True

    def status(self, incident_id: str) -> str:
        session = self._sessions.get(incident_id)
        if session is None:
            return "failed"
        if not session["done"]:
            return "running"
        return "escalated" if session["facts"].get("escalated") else "finished"

    def collect(self, incident_id: str) -> dict:
        session = self._sessions.get(incident_id)
        out = dict(session["facts"]) if session else {"notes": ["no operator session"]}
        out["notes"] = list(out.get("notes", []))
        if self.records:
            try:
                out["approvals"] = self.records.facts(incident_id, expect_diagnosis=False).get("approvals", [])
            except ApproachUnavailable as exc:
                out["notes"].append(str(exc))
        if session and not session["done"]:
            out["notes"].append("the operator had not finished when the run ended")
        return out

    def busy(self) -> bool:
        return False           # a person is not a background process; late answers are ignored after shutdown

    def shutdown(self) -> None:
        self._closed = True


def build_adapter(approach: str, environ=os.environ):
    """Real adapter for an approach name; raises ApproachUnavailable if the other member's code is missing."""
    records = Member4Records()
    if approach == "Manual":
        return ManualAdapter(records=records)
    if approach == "SentinelOps":
        return WorkflowAdapter("SentinelOps", load_entry(WORKFLOW_ENV, WORKFLOW_DEFAULTS, environ), records)
    if approach == "Baseline":
        env_name = BASELINE_ENV if environ.get(BASELINE_ENV) else WORKFLOW_ENV
        return WorkflowAdapter("Baseline", load_entry(env_name, BASELINE_DEFAULTS, environ), records)
    raise ApproachUnavailable(f"Unknown approach: {approach!r}")
