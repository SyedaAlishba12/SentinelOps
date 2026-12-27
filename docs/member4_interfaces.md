# SentinelOps — Member 4 Interfaces (Agents, Runbooks, Database, Reports)

Owner: Member 4. Status: implemented on branch `feature/ai-agents-runbooks-memory`.

This document describes how the Supervisor (Member 1), the Executor and
Monitor (Member 3) and the Dashboard (Member 2) call Member 4's code.

## 1. Conventions

- Errors are returned, never raised, as
  `{"ok": False, "error_code": "...", "message": "..."}`.
- UUIDs are accepted as `str` or `UUID` and stored as lowercase strings.
  Timestamps are timezone-aware ISO-8601 UTC.
- Functions return plain dicts that are JSON-safe, except `get_approval`
  and `list_approvals`, which return `ApprovalRecord` objects.
- Python 3.12. Configuration comes from `.env` (see `.env.example`).
  The Gemini API key is never committed.

## 2. Agents

### `diagnose_incident(alert, previous_attempts=None) -> dict`

Module: `agents/diagnoser.py`. Read-only ReAct loop over approved tools.

- `alert`: a complete `Alert` dict (`contracts/schemas.py`). Only schema
  fields are used, so scenario names or expected causes can never reach the model.
- `previous_attempts`: earlier diagnoses of the same incident. Pass the
  UNKNOWN diagnosis for the one extra investigation; the Diagnoser then uses
  a different evidence focus.

Success:

```json
{"ok": true,
 "diagnosis": {"incident_id": "...", "root_cause": "WORKER_STOPPED", "confidence": 0.95,
               "evidence": ["..."], "investigation_history": ["Checked container (payment-worker)"]},
 "metrics": {"tool_calls": 2, "llm_requests": 3, "prompt_tokens": 1800,
             "output_tokens": 120, "rate_limit_hits": 0}}
```

`root_cause` may be `UNKNOWN`. An UNKNOWN diagnosis is a normal success
result; the Supervisor must not pass it to the Remediator.
`metrics.tool_calls` is the `tool_call_count` for the experiment CSV.

Limits: at most 6 tool calls and 240 seconds per investigation
(`DIAGNOSER_MAX_TOOL_CALLS`, `DIAGNOSER_TIMEOUT_SECONDS`). Reaching the time
limit returns `LLM_TIMEOUT`.

### `propose_fix(diagnosis, history=None, alert=None) -> dict`

Module: `agents/remediator.py`. Proposes one action; never executes.

- `diagnosis`: a `Diagnosis` dict. UNKNOWN is rejected with `INVALID_INPUT`.
- `history`: earlier attempts, each
  `{"action", "target", "parameters", "outcome"}` with outcome `REJECTED`,
  `FAILED`, `TIMED_OUT` or `DENIED`. The same action and parameters are
  never proposed again.
- `alert`: optional context.

Success:

```json
{"ok": true,
 "proposal": {"incident_id": "...", "action": "restart_container", "target": "payment-worker",
              "parameters": {}, "reason": "...", "advisory_risk": "low",
              "expected_side_effects": ["..."]},
 "metrics": {"llm_requests": 1, "prompt_tokens": 900, "output_tokens": 80, "rate_limit_hits": 0}}
```

Rules enforced before a proposal is returned:

- only (action, target) pairs allowed by `contracts/policy.py`;
- `restart_container` and `rollback_deployment` use `"parameters": {}`;
- `update_approved_config` uses exactly `{"key": <str>, "version": <int >= 1>}`
  and targets `banking-api`. The key must appear in the diagnosis evidence and
  the version must be stated there as a version number (for example "version 2");
  otherwise the proposal is refused. If the evidence has no usable version, the
  Remediator answers `NO_SAFE_ALTERNATIVE` and the incident escalates.

`advisory_risk` is only the model's estimate. The Supervisor applies the fixed policy.

### Error codes (both agents)

| error_code | Meaning | Supervisor action |
|---|---|---|
| `LLM_RATE_LIMITED` | Rate limit still hit after retries | Escalate (LLM failure) |
| `LLM_UNAVAILABLE` | Provider down after retries | Escalate |
| `LLM_TIMEOUT` | Time limit reached | Escalate |
| `LLM_AUTH_ERROR` | Bad API key | Escalate |
| `LLM_INVALID_REQUEST` | Bad request or model name | Escalate |
| `LLM_INVALID_OUTPUT` | Output stayed invalid after retries | Escalate |
| `LLM_NOT_CONFIGURED` | No API key configured | Escalate |
| `INVALID_ALERT` / `INVALID_INPUT` | Bad input from the caller | Fix the caller |
| `NO_SAFE_ALTERNATIVE` | Remediator found no safe allowed action | Escalate |

Both agents write their own agent logs (`agent_name` is `diagnoser` or
`remediator`) when the incident exists, so call `save_incident` first. Pass
`log_to_db=False` to disable this.

### Diagnostic tools (Member 3 dependency)

The Diagnoser calls these from `monitor/monitoring.py`. Each returns a dict.
Until they exist the Diagnoser reports the tool as unavailable and continues.

| Function | Arguments |
|---|---|
| `get_service_logs` | `service: str` |
| `fetch_metrics` | `service: str` |
| `inspect_container` | `service: str` |
| `inspect_configuration` | `key: str \| None = None` |
| `run_health_check` | `service: str` |

Output is redacted again before it is sent to the LLM, but Member 3's
redaction layer remains the primary control.

## 3. Database (`sentinel_database`)

`data/sentinelops.db` (override with `SENTINELOPS_DB_PATH`). Created on first use.

| Function | Returns |
|---|---|
| `save_incident(alert)` | `None` on success (idempotent) or error dict |
| `update_incident_status(incident_id, status)` | `{"ok": True, ...}` or error. `resolved_at` is set on RESOLVED and ESCALATED |
| `get_incident(incident_id)` / `list_incidents(filters=None)` | dict / list of dicts. Filters: `status`, `service`, `alert_type`, `limit` |
| `save_agent_log(incident_id, agent_name, response, evidence=None, timestamp=None)` | `{"ok": True, "id"}` |
| `save_recovery_log(incident_id, executed_action, target, parameters=None, execution_result=None, health_check_result=None, recovery_timestamp=None)` | `{"ok": True, "id"}` |
| `save_escalation(escalation)` | `{"ok": True, "id"}`. Required: `incident_id`, `reason` |
| `get_escalation_details(incident_id)` | latest escalation dict or `None` |

For recovery verification, store `health_check_result={"healthy": bool, "recovered": bool}`.
Recovery is judged only from health checks.

### Approvals

| Function | Behaviour |
|---|---|
| `save_approval(approval)` | New `approval_id` creates a PENDING record. An existing ID records APPROVED, REJECTED or TIMED_OUT on that same record. Returns `{"ok": True, "created": bool, "approval": {...}}` or error |
| `get_approval(approval_id)` | `ApprovalRecord` or `None` |
| `get_approval_details(approval_id)` | dict including `decision_reason` |
| `list_approvals(incident_id=None, status=None)` | list of `ApprovalRecord` |
| `consume_approval(approval_id, incident_id, action, target, parameters)` | `True` only if one APPROVED, unconsumed record matches everything exactly (atomic) |
| `timeout_approval_if_pending(approval_id)` | `True` only if one PENDING record became TIMED_OUT (atomic) |

`ApprovalRecord` includes `decision_reason: str | None` (default `None`), so
`get_approval`, `list_approvals` and `get_approval_details` all return it.

### Log readers and database failures

| Function | Returns |
|---|---|
| `list_agent_logs(incident_id: str)` | `list[dict]`: `id`, `incident_id`, `agent_name`, `response`, `evidence`, `timestamp` |
| `list_recovery_logs(incident_id: str)` | `list[dict]`: `id`, `incident_id`, `executed_action`, `target`, `parameters`, `execution_result`, `health_check_result`, `recovery_timestamp` |

If the database fails:

- `save_*` and `update_incident_status` return the error dict with `error_code` `DATABASE_ERROR`.
- `get_*` return `None` and `list_*` return `[]`.
- `consume_approval` and `timeout_approval_if_pending` return `False`.

`save_incident` returns `None` on success, so check for failure with
`result is not None`.

Creating a request:

```python
save_approval({"incident_id": ..., "action": "rollback_deployment",
               "target": "banking-api", "parameters": {}})
```

- `approval_id` is generated if omitted; `requested_at` defaults to now.
- Risk always comes from `contracts/policy.py`; any `risk` in the request is ignored.
- Pairs not in the policy return `POLICY_DENIED`. Unknown incident returns `INCIDENT_NOT_FOUND`.

Recording a decision:

```python
save_approval({"approval_id": ..., "status": "APPROVED", "approver": "admin"})
```

- Needs `approver` for APPROVED and REJECTED; optional `decision_reason`.
- The action, target and parameters cannot change (`APPROVAL_MISMATCH`).
- A decided, timed-out or consumed record is never overwritten
  (`APPROVAL_ALREADY_DECIDED`).
- A new attempt after a rejection or a failure needs a new request and a new `approval_id`.

Timeout watcher: call `timeout_approval_if_pending(approval_id)`. If it
returns `False`, read the record with `get_approval(approval_id)` and resume
with its real status.

## 4. Runbooks and past-incident search

- `search_runbook(query, top_k=3)` (`runbooks`): searches by symptoms or keywords,
  not failure labels. Returns `{"ok": True, "results": [...]}`; an empty list
  means no runbook matched. Seven runbooks exist; there are none for
  slow database query or wrong configuration.
- `search_past_incidents(query="", service=None, limit=5, exclude_incident_id=None)`
  (`sentinel_database`): earlier incidents with diagnoses and recovery
  outcomes (`worked`, `failed`, `unknown`), plus `action_summary`.

## 5. Incident reports

`generate_incident_report(incident_id, workflow_data=None, include_evaluation_notes=False)`
(`reports/incident_report.py`) returns
`{"ok": True, "incident_id", "report": "<Markdown>", "summary": {...}}`.
`workflow_data` may include `final_status`, `retry_count` and `notes`.
`summary` holds counts and timings (diagnosis attempts, approval wait seconds,
recovery confirmed, escalated, resolution seconds).

## 6. LLM free-tier limits (Gemini, `gemini-3.5-flash-lite`)

| Limit | Value |
|---|---|
| Requests per minute | 15 |
| Tokens per minute | 250,000 |
| Requests per day | 500 (resets at midnight Pacific time) |

One simulated incident (Diagnoser plus Remediator) uses about 7 requests, so
roughly 70 incidents per day per Google project. Limits apply per project, not per key.
Run incidents one after another, not in parallel.
