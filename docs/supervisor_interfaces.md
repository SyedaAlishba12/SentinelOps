# SentinelOps — Supervisor Shared Interfaces

## 1. Purpose

This document defines the shared interfaces between the Supervisor and other SentinelOps modules.

**Status:** Updated — proposed interfaces and Member 1 decisions documented; pending team review.

**Owner:** Member 1 (Supervisor and Orchestration)

---

## 2. Supervisor Workflow Interface

Function:

`run_incident_workflow(alert: Alert, approach: str = "agentic") -> dict`

### Caller

Member 3 — Monitor

### Input

Complete Alert object conforming to `contracts/schemas.py`.

The Monitor generates the `incident_id`.

The Supervisor must preserve the same `incident_id` throughout the workflow.

### Supported Approaches

The Supervisor supports two approaches:

- `agentic`: Uses Member 4's Diagnoser and Remediator agents.
- `baseline`: Uses Member 2's rule-based baseline function.

The default approach is `agentic`.

Both approaches must follow the same Supervisor-controlled recovery pipeline. Neither approach can bypass the fixed recovery policy, approval process, Executor or recovery verification.

### Responsibilities

- Validate the incoming alert.
- Call Member 4's `save_incident(alert)`.
- Start one workflow per incident.
- Select the requested approach.
- Coordinate diagnosis and remediation.
- Enforce the fixed recovery policy.
- Request approval when required.
- Coordinate execution through Member 3's Executor.
- Coordinate deterministic recovery verification.
- Resolve, retry or escalate the incident.

### Proposed Output

```json
{
    "incident_id": "uuid",
    "service": "payment-worker",
    "status": "INVESTIGATING",
    "approach": "agentic",
    "retry_count": 0,
    "approval_id": null,
    "errors": []
}
```

The same `incident_id` must not create duplicate workflows.

---

## 3. Baseline and Agentic Interfaces

### 3.1 Baseline Approach

**Owner:** Member 2

Function:

`baseline.rules.propose_remediation(alert: Alert) -> RemediationProposal | None`

Purpose:

Provides a rule-based remediation proposal for comparison with the agentic approach.

Responsibilities:

- Analyze the incoming alert using predefined rules.
- Return a valid `RemediationProposal` or `None`.
- Preserve the original incident ID.
- Provide the proposed action, target, parameters, reason and expected side effects.
- Do not execute recovery actions.
- Do not create approval records independently.
- Do not bypass the Supervisor's fixed recovery policy.

The Supervisor calls this function when:

`approach="baseline"`

### 3.2 Agentic Approach

**Owner:** Member 4

The agentic approach uses two separate agents:

**Diagnoser**
- Investigates the incident.
- Uses approved diagnostic tools and available evidence.
- Identifies the possible root cause.
- Produces a `Diagnosis`.

**Remediator**
- Uses the diagnosis and available evidence.
- Suggests an appropriate recovery action.
- Produces a `RemediationProposal`.

The Supervisor coordinates both agents when:

`approach="agentic"`

### 3.3 Common Recovery Pipeline

Both approaches must follow the same recovery pipeline:

1. Receive and validate the remediation proposal.
2. Verify the incident ID.
3. Check the fixed recovery policy.
4. Request human approval when required.
5. Execute through Member 3's Executor.
6. Verify service health using deterministic health checks.
7. Resolve, retry or escalate the incident.

**Important:** Baseline is a comparison approach, not a replacement for the agentic Diagnoser and Remediator.

---

## 4. Approval Service API

**Owner:** Member 1

**Consumer:** Member 2 — Streamlit Dashboard

**Base URL:**

`http://127.0.0.1:8001`

### Endpoints

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/health` | Check Approval API health |
| GET | `/approvals/pending` | List pending approvals |
| GET | `/approvals/history` | List previous approval records |
| GET | `/approvals/{approval_id}` | Get approval details |
| POST | `/approvals/{approval_id}/decision` | Submit approval decision |

Workflow endpoints planned for later implementation:

| Method | Endpoint | Purpose |
|---|---|---|
| POST | `/workflows/start` | Start an incident workflow |
| GET | `/workflows/{incident_id}` | Get workflow status |

### 4.1 List Pending Approvals

GET `/approvals/pending`

Returns a list of approval requests with status `PENDING`.

The dashboard uses these records to display:

- Proposed action.
- Target service.
- Parameters.
- Reason for the proposed recovery.
- Expected side effects.
- Risk level.
- Request and expiry time.

### 4.2 Approval History

GET `/approvals/history`

Returns previous approval records, including:

- `APPROVED`
- `REJECTED`
- `TIMED_OUT`

Each record must identify its related incident and proposed action.

Pending approval requests are displayed through the pending endpoint.

### 4.3 Get Approval Details

GET `/approvals/{approval_id}`

Returns the details of one approval request.

If the approval ID does not exist, the API returns HTTP `404`.

### 4.4 Submit Approval Decision

POST `/approvals/{approval_id}/decision`

Request:

```json
{
    "decision": "APPROVED",
    "approver": "admin",
    "decision_reason": "Approved after reviewing the proposal."
}
```

Allowed human decisions:

- `APPROVED`
- `REJECTED`

The dashboard cannot submit `TIMED_OUT`.

The `decision_reason` field is optional.

The Supervisor records the decision and resumes the paused workflow.

Only a still-`PENDING` approval can receive a decision.

A decision submitted for an already-decided or timed-out approval returns HTTP `409`.

---

## 5. Approval Response Fields

The dashboard API response must expose the following information:

| Field | Description |
|---|---|
| `approval_id` | Unique approval ID |
| `incident_id` | Related incident |
| `action` | Proposed recovery action |
| `target` | Target service |
| `parameters` | Recovery parameters |
| `reason` | Why the recovery was proposed |
| `expected_side_effects` | Expected consequences |
| `risk` | Risk derived from fixed policy |
| `status` | Current approval status |
| `requested_at` | Approval request timestamp |
| `expires_at` | Approval expiry timestamp |
| `approver` | Person who made the decision |
| `decided_at` | Decision timestamp |
| `decision_reason` | Optional decision explanation |

### Response Rules

- `expires_at` is calculated as `requested_at + 5 minutes`.
- Approval timeout is configurable.
- `reason` and `expected_side_effects` come from the associated `RemediationProposal`.
- `decision_reason` is optional.
- Fields unavailable for a particular record may be `null`.
- The API may combine approval information with the associated proposal details.
- These additional response fields do not automatically require changes to the shared `ApprovalRecord` schema.

### Example Approval Response

```json
{
    "approval_id": "uuid",
    "incident_id": "uuid",
    "action": "restart_container",
    "target": "payment-worker",
    "parameters": {},
    "reason": "Payment worker is unresponsive.",
    "expected_side_effects": [
        "Temporary interruption of payment processing"
    ],
    "risk": "high",
    "status": "PENDING",
    "requested_at": "2026-12-20T12:00:00Z",
    "expires_at": "2026-12-20T12:05:00Z",
    "approver": null,
    "decided_at": null,
    "decision_reason": null
}
```

### API Error Responses

| HTTP Status | Meaning |
|---|---|
| 400 | Invalid request or validation error |
| 404 | Approval ID not found |
| 409 | Approval already decided or timed out |
| 500 | Unexpected server error |

Error responses should use a consistent format:

```json
{
    "detail": "Approval is no longer pending."
}
```

---

## 6. Approval Rules

- Each approval request has a unique `approval_id`.
- Approval records use the existing `ApprovalRecord` schema.
- Risk comes from `contracts/policy.py`.
- Previous approval records must not be overwritten.
- Rejected proposals return to the Remediator for reconsideration in the agentic approach.
- In the baseline approach, the Supervisor may request a safe alternative using the available baseline mechanism.
- A timed-out approval must never execute an action.
- Approval timeout is five minutes and configurable.
- The timeout watcher uses Member 4's atomic `timeout_approval_if_pending()` function.
- If timeout fails, retrieve the latest stored decision.
- An approved action must match the exact incident, action, target and parameters.
- Member 3's Executor must independently verify policy and consume approval before execution.
- The Supervisor must not consume approvals on behalf of the Executor.

---

## 7. Workflow Statuses

Use `IncidentStatus` from `contracts/enums.py`.

- `DETECTED`
- `INVESTIGATING`
- `PENDING_APPROVAL`
- `RECOVERING`
- `RESOLVED`
- `FAILED`
- `ESCALATED`

`ApprovalDecision` is separate from `IncidentStatus`.

A rejected approval does not automatically mean the incident has failed. The Supervisor should reconsider the proposal or escalate when no safe alternative is available.

---

## 8. Retry and Timeout Rules

Proposed settings — pending final team confirmation:

- UNKNOWN diagnosis: one additional investigation with a different evidence focus.
- Recovery retries: maximum two additional attempts.
- Approval timeout: five minutes, configurable.
- Rejected proposal: request a safe alternative.
- Controlled LLM failure: escalate.
- Docker recovery actions: serialized using a lock.

The Supervisor must not blindly repeat failed actions.

---

## 9. Shared Module Dependencies

### Member 1 — Supervisor and Orchestration

Responsible for:

- Supervisor workflow orchestration.
- Fixed recovery policy enforcement.
- Approval API and approval coordination.
- Workflow status management.
- Retry and escalation routing.
- Shared interface documentation.
- Integration coordination.

### Member 2 — Banking Application and Dashboard

Responsible for:

- Banking application.
- Payment worker.
- Configuration versioning.
- Fault injection hooks.
- Baseline remediation proposal function.
- Streamlit dashboard.
- Dashboard integration with Supervisor APIs.

### Member 3 — Infrastructure and Executor

Responsible for:

- Docker infrastructure.
- Monitoring and alert generation.
- Guarded recovery execution.
- Deterministic health-check and recovery-verification support.
- Infrastructure experiments.

### Member 4 — Agents and Database

Responsible for:

- Diagnoser agent.
- Remediator agent.
- Runbooks and investigation memory.
- Incident persistence.
- Approval persistence.
- Atomic approval consumption and timeout.
- Escalation and recovery history storage.

---

## 10. Diagnostic Allowlist

The shared diagnostic allowlist is defined in:

`contracts/policy.py`

It is generated from `DiagnosticTool` in:

`contracts/enums.py`

Only approved read-only diagnostic tools may be used by the Diagnoser.

Recovery actions must go through the Supervisor and Executor.

---

## 11. Contract Change Rules

- Shared schemas and enums must remain consistent.
- Do not create duplicate shared models.
- Discuss changes before modifying shared contracts.
- Coordinate API changes with the dashboard owner.
- Coordinate database interfaces with Member 4.
- Coordinate execution interfaces with Member 3.
- Changes affecting multiple modules must be communicated before integration.
- Any change to an agreed interface must be documented.

---

## 12. Review Checklist

- [ ] Member 1 — Supervisor interfaces
- [ ] Member 1 — Approval API requirements
- [ ] Member 2 — Dashboard API requirements
- [ ] Member 2 — Baseline interface
- [ ] Member 3 — Monitor and Executor interfaces
- [ ] Member 4 — Agent and database interfaces
- [ ] Retry and timeout settings confirmed
- [ ] Approval response and error formats confirmed
- [ ] Baseline and agentic approaches confirmed
- [ ] Dashboard history and expiry fields confirmed
