
# SentinelOps — Supervisor Shared Interfaces

## 1. Purpose

This document defines the proposed interfaces between the
Supervisor and other SentinelOps modules.

Status: Proposed — pending team review.

Owner: Member 1 (Supervisor and Orchestration)

---

## 2. Supervisor Workflow Interface

Function:

`run_incident_workflow(alert: dict) -> dict`

### Caller
Member 3 — Monitor

### Input
Complete Alert conforming to contracts/schemas.py.

The Monitor generates the incident_id.

The Supervisor must preserve the same incident_id
throughout the workflow.

### Responsibilities

- Validate the incoming alert.
- Call Member 4's save_incident(alert).
- Start one workflow per incident.
- Coordinate diagnosis and remediation.
- Enforce the fixed recovery policy.
- Request approval when required.
- Coordinate execution and recovery verification.
- Resolve or escalate the incident.

### Proposed output

```json
{
    "incident_id": "uuid",
    "service": "payment-worker",
    "status": "INVESTIGATING",
    "retry_count": 0,
    "approval_id": null
}
```

---

## 3. Approval Service API

Owner: Member 1

Consumer: Member 2 — Streamlit Dashboard

Base URL: To be finalized during implementation.

### Endpoints

| Method | Endpoint | Purpose |
|---|---|---|
| POST | /workflows/start | Start a workflow |
| GET | /workflows/{incident_id} | Get workflow status |
| GET | /approvals/pending | List pending approvals |
| POST | /approvals/{approval_id} | Submit approval decision |

### 3.1 Start Workflow

POST /workflows/start

Request:
Complete Alert object from contracts/schemas.py.

Response:
Current workflow status.

The same incident_id must not create duplicate workflows.

### 3.2 Get Workflow Status

GET /workflows/{incident_id}

Proposed response:

```json
{
    "incident_id": "uuid",
    "service": "payment-worker",
    "status": "PENDING_APPROVAL",
    "retry_count": 0,
    "approval_id": "uuid"
}
```

### 3.3 List Pending Approvals

GET /approvals/pending

Response:
A list of ApprovalRecord objects with status PENDING.

The dashboard uses these records to display
the proposed action, target, parameters and risk.

### 3.4 Submit Approval

POST /approvals/{approval_id}

Request:

```json
{
    "decision": "APPROVED",
    "approver": "admin"
}
```

Allowed human decisions:

- APPROVED
- REJECTED

The dashboard cannot submit TIMED_OUT.

The Supervisor records the decision and resumes
the paused workflow.

Only a still-PENDING approval can receive a decision.

---

## 4. Approval Rules

- Each approval request has a unique approval_id.
- Approval records use the existing ApprovalRecord schema.
- Risk comes from contracts/policy.py.
- Previous approval records must not be overwritten.
- Rejected proposals return to the Remediator.
- A timed-out approval must never execute an action.
- The timeout watcher uses Member 4's atomic
  timeout_approval_if_pending() function.
- If timeout fails, retrieve the latest stored decision.
- An approved action must match the exact incident,
  action, target and parameters.
- Member 3's Executor must independently verify
  policy and consume approval before execution.

---

## 5. Workflow Statuses

Use IncidentStatus from contracts/enums.py.

- DETECTED
- INVESTIGATING
- PENDING_APPROVAL
- RECOVERING
- RESOLVED
- FAILED
- ESCALATED

ApprovalDecision is separate from IncidentStatus.

A rejected approval does not automatically mean
the incident has failed.

---

## 6. Retry and Timeout Rules

Proposed settings — pending team approval:

- UNKNOWN diagnosis: one additional investigation
  with a different evidence focus.
- Recovery retries: maximum two additional attempts.
- Approval timeout: five minutes, configurable.
- Rejected proposal: request a safe alternative.
- Controlled LLM failure: escalate.
- Docker recovery actions: serialized using a lock.

The Supervisor must not blindly repeat failed actions.

---

## 7. Shared Module Dependencies

### Member 2 — Dashboard

Consumes the approval and workflow status API.

### Member 3 — Infrastructure and Executor

Provides alerts, guarded execution and deterministic
health-check results.

### Member 4 — Agents and Database

Provides diagnosis, remediation proposals,
incident persistence, approval persistence
and escalation storage.

---

## 8. Diagnostic Allowlist

The shared diagnostic allowlist is defined in:

contracts/policy.py

It is generated from DiagnosticTool in:

contracts/enums.py

Only approved read-only diagnostic tools may be
used by the Diagnoser.

Recovery actions must go through the Supervisor
and Executor.

---

## 9. Contract Change Rules

- Shared schemas and enums must remain consistent.
- Do not create duplicate shared models.
- Discuss changes before modifying shared contracts.
- Coordinate API changes with the dashboard owner.
- Coordinate database interfaces with Member 4.
- Coordinate execution interfaces with Member 3.

---

## 10. Review Checklist

- [ ] Member 1 — Supervisor interfaces
- [ ] Member 2 — Dashboard API requirements
- [ ] Member 3 — Monitor and Executor interfaces
- [ ] Member 4 — Agent and database interfaces
- [ ] Retry and timeout settings agreed
- [ ] Approval API response and error formats agreed
