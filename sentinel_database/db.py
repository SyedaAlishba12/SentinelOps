"""SentinelOps incident database service (Member 4).

Owns data/sentinelops.db: incidents, agent logs, approvals, recovery logs
and escalations. Banking data never goes here.

Conventions (from the team contract):
- Errors are returned as {"ok": False, "error_code": "...", "message": "..."}
  and never raised to callers.
- UUIDs are stored as lowercase strings; timestamps are ISO-8601 UTC.
- get_approval() returns an ApprovalRecord or None; consume_approval() and
  timeout_approval_if_pending() return bool.
"""

from __future__ import annotations

import functools
import json
import os
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from pydantic import ValidationError
from sqlalchemy import create_engine, event, inspect, select, text, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from contracts.enums import (
    ApprovalDecision,
    IncidentStatus,
    RecoveryAction,
    ServiceName,
)
from contracts.policy import get_action_policy
from contracts.schemas import Alert, ApprovalRecord
from sentinel_database.models import (
    AgentLog,
    Approval,
    Base,
    Escalation,
    Incident,
    RecoveryLog,
)

DEFAULT_DB_PATH = Path(__file__).resolve().parents[1] / "data" / "sentinelops.db"

_engine = None
_session_factory: sessionmaker[Session] | None = None
_config_lock = threading.Lock()

_TERMINAL_STATUSES = {IncidentStatus.RESOLVED.value, IncidentStatus.ESCALATED.value}


# --------------------------------------------------------------------------
# Engine / session setup
# --------------------------------------------------------------------------

def _default_url() -> str:
    path = Path(os.environ.get("SENTINELOPS_DB_PATH", str(DEFAULT_DB_PATH)))
    path.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{path.as_posix()}"


def _sqlite_pragmas(dbapi_connection, _record) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA busy_timeout=30000")
    cursor.close()


def configure_database(url: str | None = None) -> None:
    """(Re)configure the engine and create tables. Tests pass a temp URL."""
    global _engine, _session_factory
    with _config_lock:
        if _engine is not None:
            _engine.dispose()
        engine = create_engine(url or _default_url(), future=True)
        if engine.dialect.name == "sqlite":
            event.listen(engine, "connect", _sqlite_pragmas)
        Base.metadata.create_all(engine)

        # create_all() does not add columns to an existing SQLite table.
        # Apply these additive changes safely for existing databases.
        if engine.dialect.name == "sqlite":
            approval_columns = {
                column["name"]
                for column in inspect(engine).get_columns("approvals")
            }

            with engine.begin() as connection:
                if "reason" not in approval_columns:
                    connection.execute(
                        text("ALTER TABLE approvals ADD COLUMN reason TEXT")
                    )

                if "expected_side_effects" not in approval_columns:
                    connection.execute(
                        text(
                            "ALTER TABLE approvals "
                            "ADD COLUMN expected_side_effects TEXT"
                        )
                    )
        _engine = engine
        _session_factory = sessionmaker(bind=engine, expire_on_commit=False)


def init_db() -> None:
    """Create the database file and tables if needed."""
    if _session_factory is None:
        configure_database()
    else:
        Base.metadata.create_all(_engine)


@contextmanager
def session_scope() -> Iterator[Session]:
    if _session_factory is None:
        configure_database()
    session = _session_factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def _err(code: str, message: str) -> dict:
    return {"ok": False, "error_code": code, "message": message}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(timezone.utc).isoformat() if value else None


def _uuid_str(value: Any) -> str:
    """Normalise a UUID (str or UUID) to a lowercase string; ValueError if bad."""
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, str):
        return str(uuid.UUID(value))
    raise ValueError("Not a valid UUID.")


def _enum_value(enum_cls, value: Any) -> str:
    if isinstance(value, enum_cls):
        return value.value
    return enum_cls(value).value


def _parse_dt(value: Any, default: datetime | None = None) -> datetime | None:
    if value is None:
        return default
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        parsed = datetime.fromisoformat(value)
    else:
        raise ValueError("Timestamp must be a datetime or ISO-8601 string.")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("Timestamp must include timezone information.")
    return parsed.astimezone(timezone.utc)


def _jsonable(value: Any) -> Any:
    """Make a value safely JSON-storable (UUID, datetime, enums -> str)."""
    return json.loads(json.dumps(value, default=_json_default))


def _json_default(obj: Any) -> Any:
    if isinstance(obj, datetime):
        return _iso(obj)
    if hasattr(obj, "value"):  # Enum
        return obj.value
    return str(obj)


def _canonical_params(parameters: Any) -> str:
    """Canonical JSON used for exact parameter matching (raises on bad input)."""
    if not isinstance(parameters, dict):
        raise ValueError("parameters must be a dict.")
    return json.dumps(
        parameters,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def _db_errors(func):
    """Turn unexpected database failures into the shared error format."""

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except SQLAlchemyError as exc:
            return _err("DATABASE_ERROR", f"{type(exc).__name__}: {exc}")

    return wrapper


def _read_safe(default_factory):
    """Read-only functions return None / [] if the database fails."""

    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            try:
                return func(*args, **kwargs)
            except SQLAlchemyError:
                return default_factory()

        return wrapper

    return decorator


def _incident_dict(row: Incident) -> dict:
    return {
        "incident_id": row.incident_id,
        "service": row.service,
        "alert_type": row.alert_type,
        "severity": row.severity,
        "description": row.description,
        "status": row.status,
        "related_to_incident_id": row.related_to_incident_id,
        "recent_deployment": row.recent_deployment,
        "alert": row.alert,
        "created_at": _iso(row.created_at),
        "resolved_at": _iso(row.resolved_at),
    }


def _to_approval_record(row: Approval) -> ApprovalRecord:
    return ApprovalRecord(
        approval_id=row.approval_id,
        incident_id=row.incident_id,
        action=row.action,
        target=row.target,
        parameters=json.loads(row.parameters),
        risk=row.risk,
        status=row.status,
        approver=row.approver,
        requested_at=row.requested_at,
        decided_at=row.decided_at,
        consumed_at=row.consumed_at,
        decision_reason=row.decision_reason,
    )


def _incident_exists(session: Session, incident_id: str) -> bool:
    return session.get(Incident, incident_id) is not None


# --------------------------------------------------------------------------
# Incidents
# --------------------------------------------------------------------------

@_db_errors
def save_incident(alert: dict) -> dict | None:
    """Create the incident record from the Monitor's complete alert.

    Returns None on success (matches the shared contract) and is idempotent:
    saving the same incident_id again does nothing. Returns the shared error
    dict if the alert is invalid.
    """
    try:
        validated = Alert.model_validate(alert)
    except ValidationError as exc:
        return _err("INVALID_ALERT", str(exc))

    incident_id = str(validated.incident_id)
    with session_scope() as session:
        if _incident_exists(session, incident_id):
            return None
        session.add(
            Incident(
                incident_id=incident_id,
                service=validated.service.value,
                alert_type=validated.alert_type.value,
                severity=validated.severity,
                description=validated.description,
                status=IncidentStatus.DETECTED.value,
                related_to_incident_id=(
                    str(validated.related_to_incident_id)
                    if validated.related_to_incident_id
                    else None
                ),
                recent_deployment=validated.recent_deployment,
                alert=validated.model_dump(mode="json"),
                created_at=validated.timestamp,
            )
        )
        try:
            session.flush()
        except IntegrityError:
            session.rollback()

            # A concurrent caller may have inserted this same incident.
            # Only treat it as a harmless duplicate if it really exists.
            if _incident_exists(session, incident_id):
                return None

            # It was not a duplicate. Let _db_errors report the failure.
            raise
    return None


@_db_errors
def update_incident_status(incident_id: str, status: str) -> dict:
    try:
        incident_id = _uuid_str(incident_id)
        status_value = _enum_value(IncidentStatus, status)
    except ValueError:
        return _err("INVALID_INPUT", "Invalid incident_id or status.")

    with session_scope() as session:
        row = session.get(Incident, incident_id)
        if row is None:
            return _err("INCIDENT_NOT_FOUND", f"No incident {incident_id}.")
        row.status = status_value
        if status_value in _TERMINAL_STATUSES:
            row.resolved_at = _utc_now()
        else:
            row.resolved_at = None
        return {"ok": True, "incident_id": incident_id, "status": status_value}


@_read_safe(lambda: None)
def get_incident(incident_id: str) -> dict | None:
    try:
        incident_id = _uuid_str(incident_id)
    except ValueError:
        return None
    with session_scope() as session:
        row = session.get(Incident, incident_id)
        return _incident_dict(row) if row else None


@_read_safe(list)
def list_incidents(filters: dict | None = None) -> list[dict]:
    """List incidents, newest first. Filters: status, service, alert_type, limit."""
    filters = filters or {}
    stmt = select(Incident).order_by(Incident.created_at.desc())
    for key in ("status", "service", "alert_type"):
        if filters.get(key) is not None:
            value = filters[key]
            value = getattr(value, "value", value)
            stmt = stmt.where(getattr(Incident, key) == value)
    stmt = stmt.limit(int(filters.get("limit", 100)))
    with session_scope() as session:
        return [_incident_dict(r) for r in session.scalars(stmt)]


# --------------------------------------------------------------------------
# Agent, recovery and escalation logs
# --------------------------------------------------------------------------

@_db_errors
def save_agent_log(
    incident_id: str,
    agent_name: str,
    response: Any,
    evidence: list[str] | None = None,
    timestamp: datetime | str | None = None,
) -> dict:
    try:
        incident_id = _uuid_str(incident_id)
        when = _parse_dt(timestamp, _utc_now())
    except ValueError as exc:
        return _err("INVALID_INPUT", str(exc))
    if not agent_name:
        return _err("INVALID_INPUT", "agent_name is required.")

    with session_scope() as session:
        if not _incident_exists(session, incident_id):
            return _err("INCIDENT_NOT_FOUND", f"No incident {incident_id}.")
        row = AgentLog(
            incident_id=incident_id,
            agent_name=agent_name,
            response=_jsonable(response),
            evidence=_jsonable(evidence) if evidence is not None else None,
            timestamp=when,
        )
        session.add(row)
        session.flush()
        return {"ok": True, "id": row.id}


@_read_safe(list)
def list_agent_logs(incident_id: str) -> list[dict]:
    try:
        incident_id = _uuid_str(incident_id)
    except ValueError:
        return []
    stmt = (
        select(AgentLog)
        .where(AgentLog.incident_id == incident_id)
        .order_by(AgentLog.timestamp, AgentLog.id)
    )
    with session_scope() as session:
        return [
            {
                "id": r.id,
                "incident_id": r.incident_id,
                "agent_name": r.agent_name,
                "response": r.response,
                "evidence": r.evidence,
                "timestamp": _iso(r.timestamp),
            }
            for r in session.scalars(stmt)
        ]


@_db_errors
def save_recovery_log(
    incident_id: str,
    executed_action: str,
    target: str,
    parameters: dict | None = None,
    execution_result: dict | None = None,
    health_check_result: dict | None = None,
    recovery_timestamp: datetime | str | None = None,
) -> dict:
    try:
        incident_id = _uuid_str(incident_id)
        action_value = _enum_value(RecoveryAction, executed_action)
        target_value = _enum_value(ServiceName, target)
        when = _parse_dt(recovery_timestamp, _utc_now())
    except ValueError as exc:
        return _err("INVALID_INPUT", str(exc))

    with session_scope() as session:
        if not _incident_exists(session, incident_id):
            return _err("INCIDENT_NOT_FOUND", f"No incident {incident_id}.")
        row = RecoveryLog(
            incident_id=incident_id,
            executed_action=action_value,
            target=target_value,
            parameters=_jsonable(parameters or {}),
            execution_result=_jsonable(execution_result),
            health_check_result=_jsonable(health_check_result),
            recovery_timestamp=when,
        )
        session.add(row)
        session.flush()
        return {"ok": True, "id": row.id}


@_read_safe(list)
def list_recovery_logs(incident_id: str) -> list[dict]:
    try:
        incident_id = _uuid_str(incident_id)
    except ValueError:
        return []
    stmt = (
        select(RecoveryLog)
        .where(RecoveryLog.incident_id == incident_id)
        .order_by(RecoveryLog.recovery_timestamp, RecoveryLog.id)
    )
    with session_scope() as session:
        return [
            {
                "id": r.id,
                "incident_id": r.incident_id,
                "executed_action": r.executed_action,
                "target": r.target,
                "parameters": r.parameters,
                "execution_result": r.execution_result,
                "health_check_result": r.health_check_result,
                "recovery_timestamp": _iso(r.recovery_timestamp),
            }
            for r in session.scalars(stmt)
        ]


@_db_errors
def save_escalation(escalation: dict) -> dict:
    """Store an escalation. Required: incident_id, reason."""
    if not isinstance(escalation, dict):
        return _err("INVALID_INPUT", "escalation must be a dict.")
    try:
        incident_id = _uuid_str(escalation.get("incident_id"))
        created = _parse_dt(escalation.get("created_at"), _utc_now())
    except ValueError as exc:
        return _err("INVALID_INPUT", str(exc))
    reason = escalation.get("reason")
    if not reason or not isinstance(reason, str):
        return _err("INVALID_INPUT", "reason is required.")

    def field(name: str) -> Any:
        value = escalation.get(name)
        return _jsonable(value) if value is not None else None

    with session_scope() as session:
        if not _incident_exists(session, incident_id):
            return _err("INCIDENT_NOT_FOUND", f"No incident {incident_id}.")
        row = Escalation(
            incident_id=incident_id,
            reason=reason,
            diagnosis_attempts=field("diagnosis_attempts"),
            actions_proposed=field("actions_proposed"),
            actions_attempted=field("actions_attempted"),
            execution_outcomes=field("execution_outcomes"),
            last_health_state=field("last_health_state"),
            recommended_investigation=escalation.get("recommended_investigation"),
            created_at=created,
        )
        session.add(row)
        session.flush()
        return {"ok": True, "id": row.id}


@_read_safe(lambda: None)
def get_escalation_details(incident_id: str) -> dict | None:
    """Return the most recent escalation for an incident, or None."""
    try:
        incident_id = _uuid_str(incident_id)
    except ValueError:
        return None
    stmt = (
        select(Escalation)
        .where(Escalation.incident_id == incident_id)
        .order_by(Escalation.created_at.desc(), Escalation.id.desc())
        .limit(1)
    )
    with session_scope() as session:
        r = session.scalars(stmt).first()
        if r is None:
            return None
        return {
            "id": r.id,
            "incident_id": r.incident_id,
            "reason": r.reason,
            "diagnosis_attempts": r.diagnosis_attempts,
            "actions_proposed": r.actions_proposed,
            "actions_attempted": r.actions_attempted,
            "execution_outcomes": r.execution_outcomes,
            "last_health_state": r.last_health_state,
            "recommended_investigation": r.recommended_investigation,
            "created_at": _iso(r.created_at),
        }


# --------------------------------------------------------------------------
# Approvals
# --------------------------------------------------------------------------

def _create_approval(session: Session, approval_id: str, data: dict) -> dict:
    try:
        incident_id = _uuid_str(data.get("incident_id"))
        action = _enum_value(RecoveryAction, data.get("action"))
        target = _enum_value(ServiceName, data.get("target"))
        canonical = _canonical_params(data.get("parameters", {}))
        requested_at = _parse_dt(data.get("requested_at"), _utc_now())
        status = _enum_value(ApprovalDecision, data.get("status", "PENDING"))
    except (ValueError, TypeError) as exc:
        return _err("INVALID_INPUT", str(exc))

    if status != ApprovalDecision.PENDING.value:
        return _err(
            "INVALID_INITIAL_STATUS",
            "A new approval request must be created with status PENDING.",
        )

    policy = get_action_policy(RecoveryAction(action), ServiceName(target))
    if policy is None:
        return _err(
            "POLICY_DENIED",
            f"({action}, {target}) is not allowed by the fixed policy.",
        )

    if not _incident_exists(session, incident_id):
        return _err("INCIDENT_NOT_FOUND", f"No incident {incident_id}.")

    row = Approval(
        approval_id=approval_id,
        incident_id=incident_id,
        action=action,
        target=target,
        parameters=canonical,
        risk=policy["risk"],  # always the fixed policy risk, never the agent's
        status=ApprovalDecision.PENDING.value,
        approver=None,
        requested_at=requested_at,
        decided_at=None,
        consumed_at=None,
        reason=data.get("reason"),
        expected_side_effects=json.dumps(
            data.get("expected_side_effects", []),
            ensure_ascii=False,
        ),
        decision_reason=None,
    )
    session.add(row)
    try:
        session.flush()
    except IntegrityError:
        session.rollback()
        return _err("APPROVAL_EXISTS", "An approval with this ID already exists.")
    return {
        "ok": True,
        "created": True,
        "approval": _to_approval_record(row).model_dump(mode="json"),
    }

def _escalate_timed_out_incident(
    session: Session,
    incident_id: str,
) -> None:
    """Escalate a pending incident when no actionable approval remains."""

    other_approval_exists = session.scalar(
        select(Approval.approval_id)
        .where(
            Approval.incident_id == incident_id,
            (
                (Approval.status == ApprovalDecision.PENDING.value)
                | (
                    (Approval.status == ApprovalDecision.APPROVED.value)
                    & Approval.consumed_at.is_(None)
                )
            ),
        )
        .limit(1)
    )

    if other_approval_exists is not None:
        return

    session.execute(
        update(Incident)
        .where(
            Incident.incident_id == incident_id,
            Incident.status == IncidentStatus.PENDING_APPROVAL.value,
        )
        .values(
            status=IncidentStatus.ESCALATED.value,
            resolved_at=_utc_now(),
        )
    )


def _record_decision(session: Session, existing: Approval, data: dict) -> dict:
    try:
        new_status = _enum_value(ApprovalDecision, data.get("status"))
        decided_at = _parse_dt(data.get("decided_at"), _utc_now())
    except (ValueError, TypeError) as exc:
        return _err("INVALID_INPUT", str(exc))

    if new_status == ApprovalDecision.PENDING.value:
        return _err("INVALID_DECISION", "A decision cannot set status back to PENDING.")

    approver = data.get("approver")
    if new_status in (ApprovalDecision.APPROVED.value, ApprovalDecision.REJECTED.value):
        if not approver or not isinstance(approver, str):
            return _err("MISSING_APPROVER", "An approver is required for this decision.")

    # The decision may not change what is being approved.
    try:
        if "incident_id" in data and _uuid_str(data["incident_id"]) != existing.incident_id:
            raise ValueError("incident_id")
        if "action" in data and _enum_value(RecoveryAction, data["action"]) != existing.action:
            raise ValueError("action")
        if "target" in data and _enum_value(ServiceName, data["target"]) != existing.target:
            raise ValueError("target")
        if "parameters" in data and _canonical_params(data["parameters"]) != existing.parameters:
            raise ValueError("parameters")
    except (ValueError, TypeError) as exc:
        return _err(
            "APPROVAL_MISMATCH",
            f"Decision does not match the original request ({exc}).",
        )

    # Enforce the approval deadline before accepting a human decision.
    if new_status in (
        ApprovalDecision.APPROVED.value,
        ApprovalDecision.REJECTED.value,
    ):
        timeout_seconds = max(
            1.0, float(os.environ.get("APPROVAL_TIMEOUT_SECONDS", "300"))
        )
        now = _utc_now()
        cutoff = now - timedelta(seconds=timeout_seconds)

        expired = session.execute(
            update(Approval)
            .where(
                Approval.approval_id == existing.approval_id,
                Approval.status == ApprovalDecision.PENDING.value,
                Approval.consumed_at.is_(None),
                Approval.requested_at <= cutoff,
            )
            .values(
                status=ApprovalDecision.TIMED_OUT.value,
                decided_at=now,
                decision_reason="Approval request timed out.",
            )
        )

        if expired.rowcount == 1:
            _escalate_timed_out_incident(
                 session,
                 existing.incident_id,
            )
            return _err(
                "APPROVAL_ALREADY_DECIDED",
                "This approval has expired and cannot be changed.",
            )

    # One atomic conditional update: only a still-PENDING, unconsumed record
    # can receive a decision.
    result = session.execute(
        update(Approval)
        .where(
            Approval.approval_id == existing.approval_id,
            Approval.status == ApprovalDecision.PENDING.value,
            Approval.consumed_at.is_(None),
        )
        .values(
            status=new_status,
            approver=approver,
            decided_at=decided_at,
            decision_reason=data.get("decision_reason"),
        )
    )
    if result.rowcount != 1:
        return _err(
            "APPROVAL_ALREADY_DECIDED",
            "This approval is no longer PENDING and cannot be changed.",
        )
    session.refresh(existing)
    return {
        "ok": True,
        "created": False,
        "approval": _to_approval_record(existing).model_dump(mode="json"),
    }


@_db_errors
def save_approval(approval: dict) -> dict:
    """Create a PENDING approval request, or record a decision on one.

    New ID  -> creates a PENDING record (policy-checked, risk from policy.py).
    Existing ID -> records APPROVED / REJECTED / TIMED_OUT on that same record,
    preserving requested_at, and only while it is still PENDING.
    """
    if not isinstance(approval, dict):
        return _err("INVALID_INPUT", "approval must be a dict.")
    raw_id = approval.get("approval_id")
    try:
        approval_id = _uuid_str(raw_id) if raw_id is not None else str(uuid.uuid4())
    except ValueError:
        return _err("INVALID_APPROVAL_ID", "approval_id must be a valid UUID.")

    with session_scope() as session:
        existing = session.get(Approval, approval_id)
        if existing is None:
            return _create_approval(session, approval_id, approval)
        return _record_decision(session, existing, approval)


@_read_safe(lambda: None)
def get_approval(approval_id: str) -> ApprovalRecord | None:
    try:
        approval_id = _uuid_str(approval_id)
    except ValueError:
        return None
    with session_scope() as session:
        row = session.get(Approval, approval_id)
        return _to_approval_record(row) if row else None


@_read_safe(lambda: None)
def get_approval_details(approval_id: str) -> dict | None:
    """Approval details including proposal and human decision reasons."""
    try:
        approval_id = _uuid_str(approval_id)
    except ValueError:
        return None

    with session_scope() as session:
        row = session.get(Approval, approval_id)

        if row is None:
            return None

        details = _to_approval_record(row).model_dump(mode="json")

        details["reason"] = row.reason
        details["expected_side_effects"] = (
            json.loads(row.expected_side_effects)
            if row.expected_side_effects
            else []
        )

        return details

@_read_safe(list)
def list_approvals(
    incident_id: str | None = None, status: str | None = None
) -> list[ApprovalRecord]:
    """Approvals oldest first, optionally filtered by incident and/or status."""
    stmt = select(Approval).order_by(Approval.requested_at, Approval.approval_id)
    try:
        if incident_id is not None:
            stmt = stmt.where(Approval.incident_id == _uuid_str(incident_id))
        if status is not None:
            stmt = stmt.where(Approval.status == _enum_value(ApprovalDecision, status))
    except ValueError:
        return []
    with session_scope() as session:
        return [_to_approval_record(r) for r in session.scalars(stmt)]


def consume_approval(
    approval_id: str,
    incident_id: str,
    action: str,
    target: str,
    parameters: dict,
) -> bool:
    """Atomically mark an approval as consumed.

    One conditional UPDATE: succeeds only if the ID, incident, action, target
    and exact parameters all match, the status is APPROVED and it has not been
    consumed yet. Returns True only when exactly one record was updated.
    """
    try:
        approval_id = _uuid_str(approval_id)
        incident_id = _uuid_str(incident_id)
        action_value = _enum_value(RecoveryAction, action)
        target_value = _enum_value(ServiceName, target)
        canonical = _canonical_params(parameters)
    except (ValueError, TypeError):
        return False

    try:
        with session_scope() as session:
            result = session.execute(
                update(Approval)
                .where(
                    Approval.approval_id == approval_id,
                    Approval.incident_id == incident_id,
                    Approval.action == action_value,
                    Approval.target == target_value,
                    Approval.parameters == canonical,
                    Approval.status == ApprovalDecision.APPROVED.value,
                    Approval.consumed_at.is_(None),
                )
                .values(consumed_at=_utc_now())
            )
            return result.rowcount == 1
    except SQLAlchemyError:
        return False


def timeout_approval_if_pending(approval_id: str) -> bool:
    """Atomically time out a pending approval and escalate its incident if needed."""
    try:
        approval_id = _uuid_str(approval_id)
    except ValueError:
        return False

    try:
        with session_scope() as session:
            incident_id = session.scalar(
                select(Approval.incident_id).where(
                    Approval.approval_id == approval_id
                )
            )

            if incident_id is None:
                return False

            result = session.execute(
                update(Approval)
                .where(
                    Approval.approval_id == approval_id,
                    Approval.status == ApprovalDecision.PENDING.value,
                )
                .values(
                    status=ApprovalDecision.TIMED_OUT.value,
                    decided_at=_utc_now(),
                    decision_reason="Approval request timed out.",
                )
            )

            if result.rowcount != 1:
                return False

            _escalate_timed_out_incident(session, incident_id)
            return True

    except SQLAlchemyError:
        return False
