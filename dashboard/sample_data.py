"""Built-in sample data so the dashboard can be built and shown before the real services exist."""
import uuid
from datetime import datetime, timedelta, timezone

from dashboard.api_client import ALLOWED_DECISIONS, ApiError
from dashboard.models import ApprovalView

APPROVAL_WINDOW = timedelta(minutes=5)


class SampleApprovalClient:
    """Behaves like the real approval service, including its 404 and 409 answers."""

    def __init__(self, now=None):
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._records: dict[str, ApprovalView] = {}
        self._seed()

    def _add(self, **fields) -> ApprovalView:
        record = ApprovalView(approval_id=str(uuid.uuid4()), incident_id=str(uuid.uuid4()), **fields)
        self._records[record.approval_id] = record
        return record

    def _seed(self) -> None:
        now = self._now()

        def pending(minutes_ago: float, **fields):
            requested = now - timedelta(minutes=minutes_ago)
            self._add(
                status="PENDING", requested_at=requested,
                expires_at=requested + APPROVAL_WINDOW, **fields,
            )

        pending(
            0.5, action="restart_container", target="postgres", risk="high",
            reason="The database stopped answering health checks.",
            expected_side_effects=["All database connections are dropped", "Payments pause until the database is back"],
        )
        pending(
            1.5, action="rollback_deployment", target="banking-api", risk="high",
            reason="Errors started right after the latest deployment.",
            expected_side_effects=["The API returns to the previous version", "The API is briefly unavailable"],
        )
        pending(
            3.0, action="update_approved_config", target="banking-api", risk="high",
            parameters={"key": "request_concurrency_limit", "version": 1},
            reason="The concurrency limit was changed and requests are being refused.",
            expected_side_effects=["Request limits return to the earlier value"],
        )

        def decided(minutes_ago: float, status: str, approver: str | None, note: str | None, **fields):
            requested = now - timedelta(minutes=minutes_ago)
            self._add(
                status=status, requested_at=requested, expires_at=requested + APPROVAL_WINDOW,
                approver=approver,
                decided_at=requested + timedelta(minutes=1 if approver else 5),
                decision_reason=note, **fields,
            )

        decided(
            40, "APPROVED", "admin", "Restart is the safe choice.",
            action="restart_container", target="payment-worker", risk="low",
            reason="The payment worker stopped processing transfers.",
            expected_side_effects=["Payment processing is briefly interrupted"],
        )
        decided(
            75, "REJECTED", "admin", "Wrong target, ask for another proposal.",
            action="rollback_deployment", target="payment-worker", risk="high",
            reason="Errors increased in the worker.",
            expected_side_effects=["The worker returns to the previous version"],
        )
        decided(
            120, "TIMED_OUT", None, None,
            action="restart_container", target="postgres", risk="high",
            reason="Database latency is very high.",
            expected_side_effects=["All database connections are dropped"],
        )

    def _expire_overdue(self) -> None:
        now = self._now()
        for approval_id, record in list(self._records.items()):
            if record.status == "PENDING" and record.expires_at and record.expires_at <= now:
                self._records[approval_id] = record.model_copy(
                    update={"status": "TIMED_OUT", "decided_at": record.expires_at}
                )

    def health(self) -> bool:
        return True

    def pending(self) -> list[ApprovalView]:
        self._expire_overdue()
        rows = [r for r in self._records.values() if r.status == "PENDING"]
        return sorted(rows, key=lambda r: r.expires_at)

    def history(self) -> list[ApprovalView]:
        self._expire_overdue()
        rows = [r for r in self._records.values() if r.status != "PENDING"]
        return sorted(rows, key=lambda r: r.decided_at or r.requested_at, reverse=True)

    def get(self, approval_id: str) -> ApprovalView:
        self._expire_overdue()
        if approval_id not in self._records:
            raise ApiError(404, "Approval not found.")
        return self._records[approval_id]

    def decide(self, approval_id, decision, approver, decision_reason=None) -> ApprovalView:
        if decision not in ALLOWED_DECISIONS:
            raise ApiError(400, "Decision must be APPROVED or REJECTED.")
        if not approver or not approver.strip():
            raise ApiError(400, "An approver name is required.")
        record = self.get(approval_id)
        if record.status != "PENDING":
            raise ApiError(409, "Approval is no longer pending.")
        updated = record.model_copy(
            update={
                "status": decision,
                "approver": approver.strip(),
                "decided_at": self._now(),
                "decision_reason": (decision_reason or "").strip() or None,
            }
        )
        self._records[approval_id] = updated
        return updated


def sample_overview() -> dict:
    """Sample data for the Overview page (real data will come from Members 3 and 4)."""
    now = datetime.now(timezone.utc)
    return {
        "services": [
            {"name": "banking-api", "status": "degraded", "detail": "Responses are slow"},
            {"name": "postgres", "status": "healthy", "detail": "Accepting connections"},
            {"name": "redis", "status": "healthy", "detail": "Responding"},
            {"name": "payment-worker", "status": "healthy", "detail": "Processing transfers"},
        ],
        "active_incidents": [
            {
                "incident_id": "INC-0007",
                "service": "banking-api",
                "alert_type": "HIGH_LATENCY",
                "status": "INVESTIGATING",
                "created_at": now - timedelta(minutes=4),
            },
        ],
        "recent_recoveries": [
            {
                "incident": "INC-0006", "service": "payment-worker", "action": "restart_container",
                "outcome": "RESOLVED", "closed": now - timedelta(minutes=38),
            },
            {
                "incident": "INC-0005", "service": "banking-api", "action": "rollback_deployment",
                "outcome": "RESOLVED", "closed": now - timedelta(hours=2),
            },
        ],
    }