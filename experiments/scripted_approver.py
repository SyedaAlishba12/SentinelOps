"""Scripted approver for automated runs (Member 3).

"Use a scripted approver that approves after a fixed delay for automated runs, so human reaction
time does not distort the results." It approves ONLY approval requests that belong to incidents of
the run being measured, ONLY while they are pending, and each one exactly once - after the same
fixed delay every time. It never approves anything it was not asked about, so a real human's
pending approvals elsewhere are untouched.

It talks to Member 1's approval service through a small "port":
    pending()  -> list of pending approvals (dicts with approval_id and incident_id)
    decide(approval_id, decision, approver) -> {"ok": True, ...} or an error dict
HttpApprovalPort uses the documented endpoints (GET /approvals/pending, POST /approvals/{id}/decision);
PythonApprovalPort wraps Member 1's functions if the harness runs in the same program.
"""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Callable
from urllib.parse import urlparse

UUID_PATTERN = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
LOCAL_HOSTS = {"127.0.0.1", "localhost"}
DEFAULT_APPROVER_NAME = "scripted_approver"


class PortError(Exception):
    pass


# ---------------------------------------------------------------- ports
class HttpApprovalPort:
    def __init__(self, base_url: str, timeout: float = 5.0, opener=urllib.request.urlopen):
        parsed = urlparse(base_url)
        if parsed.scheme != "http" or parsed.hostname not in LOCAL_HOSTS:
            raise ValueError("The approval service must be on this machine (http://127.0.0.1:<port>).")
        self.base, self.timeout, self._open = base_url.rstrip("/"), timeout, opener

    def _request(self, method: str, path: str, body: dict | None = None):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base + path, data=data, method=method,
                                         headers={"Content-Type": "application/json"})
        try:
            with self._open(request, timeout=self.timeout) as response:
                return json.loads(response.read().decode("utf-8") or "null")
        except (urllib.error.URLError, OSError, ValueError, TimeoutError) as exc:
            raise PortError(type(exc).__name__) from None

    def pending(self) -> list[dict]:
        result = self._request("GET", "/approvals/pending")
        items = result.get("approvals", result.get("items", [])) if isinstance(result, dict) else result
        return [i for i in (items or []) if isinstance(i, dict)]

    def decide(self, approval_id: str, decision: str, approver: str) -> dict:
        if not UUID_PATTERN.fullmatch(str(approval_id)):
            raise PortError("approval_id is not a UUID")
        result = self._request("POST", f"/approvals/{approval_id}/decision", {"decision": decision, "approver": approver})
        return result if isinstance(result, dict) else {"ok": True}


class PythonApprovalPort:
    def __init__(self, list_pending: Callable[[], list], submit: Callable[[str, str, str], dict]):
        self._list, self._submit = list_pending, submit

    def pending(self) -> list[dict]:
        try:
            return [i for i in (self._list() or []) if isinstance(i, dict)]
        except Exception as exc:
            raise PortError(type(exc).__name__) from None

    def decide(self, approval_id: str, decision: str, approver: str) -> dict:
        try:
            return self._submit(approval_id, decision, approver)
        except Exception as exc:
            raise PortError(type(exc).__name__) from None


# ---------------------------------------------------------------- the approver
class ScriptedApprover:
    def __init__(self, port, belongs_to_run: Callable[[str], bool], delay_seconds: float = 5.0,
                 approver: str = DEFAULT_APPROVER_NAME, max_per_incident: int = 3, poll_seconds: float = 0.5,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep):
        """belongs_to_run(incident_id) -> True only for incidents of the run being measured (required)."""
        self.port, self.belongs_to_run = port, belongs_to_run
        self.delay, self.approver, self.max_per_incident = float(delay_seconds), approver, max_per_incident
        self.poll_seconds, self._clock, self._sleep = poll_seconds, clock, sleep
        self._first_seen: dict[str, float] = {}
        self._decided: set[str] = set()
        self._attempts: dict[str, int] = {}
        self._per_incident: dict[str, int] = {}
        self.decisions: list[dict] = []
        self.errors: list[str] = []
        self._stop, self._thread = threading.Event(), None

    def step(self) -> list[str]:
        """One pass. Returns the approval ids approved in this pass."""
        try:
            pending = self.port.pending()
        except PortError as exc:
            self.errors.append(f"could not list approvals ({exc})")
            return []
        approved = []
        now = self._clock()
        for item in pending:
            approval_id, incident_id = str(item.get("approval_id", "")), str(item.get("incident_id", ""))
            if not approval_id or approval_id in self._decided or not self.belongs_to_run(incident_id):
                continue
            first = self._first_seen.setdefault(approval_id, now)
            if now - first < self.delay:
                continue
            if self._per_incident.get(incident_id, 0) >= self.max_per_incident:
                continue
            self._attempts[approval_id] = self._attempts.get(approval_id, 0) + 1
            try:
                result = self.port.decide(approval_id, "APPROVED", self.approver)
            except PortError as exc:
                result = {"ok": False, "error_code": str(exc)}
            if isinstance(result, dict) and result.get("ok") is False:
                self.errors.append(f"approval {approval_id[:8]} not accepted ({result.get('error_code')})")
                if self._attempts[approval_id] >= 3:
                    self._decided.add(approval_id)            # stop retrying a request the service refuses
                continue
            self._decided.add(approval_id)
            self._per_incident[incident_id] = self._per_incident.get(incident_id, 0) + 1
            self.decisions.append({"approval_id": approval_id, "incident_id": incident_id,
                                   "delay_seconds": self.delay})
            approved.append(approval_id)
        return approved

    # -- background use -----------------------------------------------
    def start(self) -> None:
        if self._thread:
            return
        self._stop.clear()

        def loop() -> None:
            while not self._stop.is_set():
                self.step()
                self._stop.wait(self.poll_seconds)

        self._thread = threading.Thread(target=loop, name="scripted-approver", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
            self._thread = None
