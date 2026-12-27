from datetime import datetime, timedelta, timezone
from uuid import uuid4
import unittest

from contracts.enums import ApprovalDecision, RecoveryAction, ServiceName
from contracts.schemas import ApprovalRecord
from supervisor.approval_service import ApprovalService


class TestApprovalService(unittest.TestCase):

    def setUp(self):
        self.service = ApprovalService(timeout_seconds=300)

    def make_record(self, seconds_ago=0):
        return ApprovalRecord(
            approval_id=uuid4(),
            incident_id=uuid4(),
            action=next(iter(RecoveryAction)),
            target=next(iter(ServiceName)),
            parameters={},
            risk="high",
            status=ApprovalDecision.PENDING,
            requested_at=datetime.now(timezone.utc)
            - timedelta(seconds=seconds_ago),
        )

    def test_create_and_get(self):
        record = self.make_record()

        self.service.create(record)
        result = self.service.get(record.approval_id)

        self.assertEqual(result.approval_id, record.approval_id)
        self.assertEqual(result.status, ApprovalDecision.PENDING)

    def test_list_pending(self):
        record = self.make_record()
        self.service.create(record)

        self.assertEqual(len(self.service.list_pending()), 1)

    def test_approve(self):
        record = self.make_record()
        self.service.create(record)

        result = self.service.decide(
            record.approval_id,
            ApprovalDecision.APPROVED,
            "admin",
        )

        self.assertEqual(result.status, ApprovalDecision.APPROVED)
        self.assertEqual(result.approver, "admin")
        self.assertIsNotNone(result.decided_at)

    def test_reject(self):
        record = self.make_record()
        self.service.create(record)

        result = self.service.decide(
            record.approval_id,
            ApprovalDecision.REJECTED,
            "admin",
        )

        self.assertEqual(result.status, ApprovalDecision.REJECTED)

    def test_timeout(self):
        record = self.make_record(seconds_ago=301)
        self.service.create(record)

        result = self.service.get(record.approval_id)

        self.assertEqual(result.status, ApprovalDecision.TIMED_OUT)
        self.assertEqual(len(self.service.list_pending()), 0)

    def test_duplicate_decision(self):
        record = self.make_record()
        self.service.create(record)

        self.service.decide(
            record.approval_id,
            ApprovalDecision.APPROVED,
            "admin",
        )

        with self.assertRaises(ValueError):
            self.service.decide(
                record.approval_id,
                ApprovalDecision.REJECTED,
                "admin",
            )

    def test_consume_once(self):
        record = self.make_record()
        self.service.create(record)

        self.service.decide(
            record.approval_id,
            ApprovalDecision.APPROVED,
            "admin",
        )

        result = self.service.consume(record.approval_id)
        self.assertIsNotNone(result.consumed_at)

        with self.assertRaises(ValueError):
            self.service.consume(record.approval_id)

    def test_pending_cannot_be_consumed(self):
        record = self.make_record()
        self.service.create(record)

        with self.assertRaises(ValueError):
            self.service.consume(record.approval_id)


if __name__ == "__main__":
    unittest.main(verbosity=2)
