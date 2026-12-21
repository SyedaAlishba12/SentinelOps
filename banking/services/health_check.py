import time
import uuid
from decimal import Decimal

from banking.database import SessionLocal
from banking.models import Account, Transaction

HEALTH_CHECK_AMOUNT = Decimal("1.00")


def _error(code: str, message: str) -> dict:
    return {"ok": False, "error_code": code, "message": message}


def submit_health_check_transfer(session_factory=None) -> dict:
    """
    Queue a small test transfer between the two dedicated test accounts.

    It is marked as a test transaction, uses a unique idempotency key and is
    processed by the worker exactly like any other transfer. Demo accounts and
    demo transaction history are never touched.
    """
    with (session_factory or SessionLocal)() as db:
        test_accounts = db.query(Account).filter(Account.is_test.is_(True)).all()
        if len(test_accounts) < 2:
            return _error("NO_TEST_ACCOUNTS", "Two dedicated test accounts are required")
        test_accounts.sort(key=lambda a: a.balance, reverse=True)
        sender, receiver = test_accounts[0], test_accounts[-1]  # richer account pays
        if sender.balance < HEALTH_CHECK_AMOUNT:
            return _error("INSUFFICIENT_TEST_FUNDS", "Test accounts have too little balance")
        txn = Transaction(
            idempotency_key=f"hc-{uuid.uuid4()}",
            sender_account_id=sender.id,
            receiver_account_id=receiver.id,
            amount=HEALTH_CHECK_AMOUNT,
            is_test=True,
        )
        db.add(txn)
        db.commit()
        return {"ok": True, "transaction_id": str(txn.id)}


def get_health_check_transfer(transaction_id: str, session_factory=None) -> dict:
    """Status of a health-check transfer. Refuses to show any other transaction."""
    try:
        parsed = uuid.UUID(str(transaction_id))
    except ValueError:
        return _error("INVALID_ID", "Transaction id is not valid")
    with (session_factory or SessionLocal)() as db:
        txn = db.get(Transaction, parsed)
        if txn is None or not txn.is_test:
            return _error("NOT_FOUND", "Health-check transfer not found")
        return {
            "ok": True,
            "transaction_id": str(txn.id),
            "status": txn.status,
            "processed": txn.status != "pending",
            "verified": txn.status == "successful" and txn.processed_at is not None,
        }


def run_worker_health_check(
    timeout_seconds: float = 10.0,
    poll_seconds: float = 0.5,
    session_factory=None,
    sleep=time.sleep,
) -> dict:
    """
    Real check of the payment worker: queue a test transfer, then wait for the
    worker to process it. This function never processes the transfer itself.

    Never raises. Result: {"service", "healthy", "status", "transaction_id", "elapsed_seconds"}
    """
    started = time.monotonic()

    def result(healthy: bool, status: str, transaction_id: str | None = None) -> dict:
        return {
            "service": "payment-worker",
            "healthy": healthy,
            "status": status,
            "transaction_id": transaction_id,
            "elapsed_seconds": round(time.monotonic() - started, 2),
        }

    try:
        submitted = submit_health_check_transfer(session_factory)
        if not submitted["ok"]:
            return result(False, "check_unavailable")
        transaction_id = submitted["transaction_id"]
        while True:
            current = get_health_check_transfer(transaction_id, session_factory)
            if not current["ok"]:
                return result(False, "check_unavailable", transaction_id)
            if current["status"] == "successful" and current["verified"]:
                return result(True, "running", transaction_id)
            if current["status"] == "failed":
                return result(False, "transfer_failed", transaction_id)
            if time.monotonic() - started >= timeout_seconds:
                return result(False, "not_processing", transaction_id)
            sleep(poll_seconds)
    except Exception:
        return result(False, "unknown")