from datetime import datetime, timedelta, timezone
from threading import Lock
from uuid import UUID

from contracts.enums import ApprovalDecision
from contracts.schemas import ApprovalRecord


class ApprovalService:
    """
    Temporary in-memory approval storage.

    Member 4's persistent database implementation will replace
    this storage layer during integration.
    """

    def __init__(self, timeout_seconds: int = 300):
        if timeout_seconds <= 0:
            raise ValueError("Timeout must be greater than zero.")

        self._records: dict[UUID, ApprovalRecord] = {}
        self._lock = Lock()
        self._timeout = timedelta(seconds=timeout_seconds)

    def _expire_if_needed(self, record: ApprovalRecord) -> None:
        """Expire a pending request when its deadline is reached."""
        now = datetime.now(timezone.utc)

        if (
            record.status == ApprovalDecision.PENDING
            and now >= record.requested_at + self._timeout
        ):
            record.status = ApprovalDecision.TIMED_OUT
            record.decided_at = now

    def create(self, record: ApprovalRecord) -> ApprovalRecord:
        """Store a new pending approval request."""
        with self._lock:
            if record.approval_id in self._records:
                raise ValueError("Approval ID already exists.")

            if record.status != ApprovalDecision.PENDING:
                raise ValueError("New approval must be pending.")

            self._records[record.approval_id] = record.model_copy(
                deep=True
            )

            return self._records[record.approval_id].model_copy(
                deep=True
            )

    def get(self, approval_id: UUID) -> ApprovalRecord:
        """Retrieve an approval by its ID."""
        with self._lock:
            record = self._records.get(approval_id)

            if record is None:
                raise ValueError("Approval not found.")

            self._expire_if_needed(record)

            return record.model_copy(deep=True)

    def list_pending(self) -> list[ApprovalRecord]:
        """Return all approval requests that are still pending."""
        with self._lock:
            pending = []

            for record in self._records.values():
                self._expire_if_needed(record)

                if record.status == ApprovalDecision.PENDING:
                    pending.append(record.model_copy(deep=True))

            return pending

    def decide(
        self,
        approval_id: UUID,
        decision: ApprovalDecision,
        approver: str,
    ) -> ApprovalRecord:
        """Approve or reject a pending request."""
        if decision not in (
            ApprovalDecision.APPROVED,
            ApprovalDecision.REJECTED,
        ):
            raise ValueError("Invalid approval decision.")

        if not approver or not approver.strip():
            raise ValueError("Approver is required.")

        with self._lock:
            record = self._records.get(approval_id)

            if record is None:
                raise ValueError("Approval not found.")

            self._expire_if_needed(record)

            if record.status != ApprovalDecision.PENDING:
                raise ValueError(
                    "Approval is no longer pending."
                )

            record.status = decision
            record.approver = approver.strip()
            record.decided_at = datetime.now(timezone.utc)

            return record.model_copy(deep=True)

    def consume(self, approval_id: UUID) -> ApprovalRecord:
        """
        Mark an approved request as used once.

        The Executor must independently verify that the approval
        matches the exact incident and proposed action.
        """
        with self._lock:
            record = self._records.get(approval_id)

            if record is None:
                raise ValueError("Approval not found.")

            if record.status != ApprovalDecision.APPROVED:
                raise ValueError("Approval is not approved.")

            if record.consumed_at is not None:
                raise ValueError("Approval already consumed.")

            record.consumed_at = datetime.now(timezone.utc)

            return record.model_copy(deep=True)


# Shared instance for the Supervisor and approval API.
approval_service = ApprovalService()
