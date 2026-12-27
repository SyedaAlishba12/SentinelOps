"""Reads the Executor's own audit file to find which recovery action was really executed (Member 3).

The Executor is the only component that changes the system, so its audit is the reliable record of
`action_executed`, whichever approach (Manual, Baseline, SentinelOps) asked for it.
"""
from __future__ import annotations

import json
from pathlib import Path

DEFAULT_AUDIT_PATH = Path("data") / "executor_audit.jsonl"


def read_audit(path: str | Path = DEFAULT_AUDIT_PATH) -> list[dict]:
    path = Path(path)
    if not path.exists():
        return []
    entries = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue                                  # a half-written line must not stop the harness
        if isinstance(entry, dict):
            entries.append(entry)
    return entries


def executed_actions(incident_id: str, path: str | Path = DEFAULT_AUDIT_PATH) -> list[dict]:
    """Audit entries of this incident whose action actually ran (success OR failed), oldest first."""
    return [e for e in read_audit(path)
            if e.get("incident_id") == str(incident_id) and e.get("outcome") in ("executed", "failed")]


def summarise(incident_id: str, incident_target: str | None = None,
              path: str | Path = DEFAULT_AUDIT_PATH) -> tuple[str | None, list[str]]:
    """(action_executed, notes).

    The action is written as its plain name (restart_container). When it acted on a DIFFERENT service
    than the incident's target it is written restart_container(postgres) so a wrong-target remediation
    stays visible. Several actions are joined with commas in the order they ran.
    """
    entries = [e for e in read_audit(path) if e.get("incident_id") == str(incident_id)]
    ran = [e for e in entries if e.get("outcome") in ("executed", "failed")]
    refused = [e for e in entries if e.get("outcome") in ("refused", "error")]

    def label(e: dict) -> str:
        name = str(e.get("action"))
        return name if e.get("target") in (None, incident_target) else f"{name}({e.get('target')})"

    action = ",".join(dict.fromkeys(label(e) for e in ran)) if ran else None
    notes = []
    if any(e.get("outcome") == "failed" for e in ran):
        notes.append("an executed action reported failure")
    if refused:
        notes.append(f"{len(refused)} action request(s) refused or errored by the Executor")
    return action, notes
