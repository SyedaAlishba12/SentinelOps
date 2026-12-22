from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import text

from banking.models import Account, Transaction, User
from banking.services.health_check import submit_health_check_transfer
from banking.services.integrity import check_banking_integrity, take_integrity_snapshot
from banking.services.transactions import process_transfer
from worker.worker import PaymentWorker


def make_transfer(session_factory, key, amount="10.00", **extra):
    with session_factory() as db:
        a = db.query(Account).filter_by(account_number="1001").one()
        b = db.query(Account).filter_by(account_number="2001").one()
        txn = Transaction(
            idempotency_key=key, sender_account_id=a.id, receiver_account_id=b.id,
            amount=Decimal(amount), **extra,
        )
        db.add(txn)
        db.commit()
        return txn.id


def settle(session_factory, txn_id):
    with session_factory() as db:
        process_transfer(db, txn_id)


def add_test_accounts(session_factory):
    with session_factory() as db:
        user = User(username="healthcheck", full_name="Health Check", password_hash="x")
        db.add(user)
        db.flush()
        db.add_all([
            Account(user_id=user.id, account_number="9001", balance=Decimal("1000.00"), is_test=True),
            Account(user_id=user.id, account_number="9002", balance=Decimal("0.00"), is_test=True),
        ])
        db.commit()


def test_clean_data_passes(session_factory):
    r = check_banking_integrity(session_factory=session_factory)
    assert r["ok"] and r["passed"] and r["problems"] == []
    assert r["checked_accounts"] == 2 and r["snapshot_used"] is False


def test_snapshot_ignores_test_accounts(session_factory):
    add_test_accounts(session_factory)
    snap = take_integrity_snapshot(session_factory)
    assert sorted(snap["balances"]) == ["1001", "2001"]


def test_test_accounts_and_transfers_are_ignored(session_factory):
    add_test_accounts(session_factory)
    submit_health_check_transfer(session_factory)
    with session_factory() as db:  # even a badly formed test transfer must not matter
        t = db.query(Transaction).filter(Transaction.is_test.is_(True)).one()
        t.status = "successful"
        t.processed_at = None
        db.commit()
    r = check_banking_integrity(session_factory=session_factory)
    assert r["passed"] and r["checked_transfers"] == 0


def test_detects_inconsistent_statuses(session_factory):
    now = datetime.now(timezone.utc)
    make_transfer(session_factory, "a", status="successful")                         # no processed time
    make_transfer(session_factory, "b", status="failed", processed_at=now)           # no reason
    make_transfer(session_factory, "c", status="pending", processed_at=now)          # pending but processed
    make_transfer(session_factory, "d", status="successful", processed_at=now, failure_reason="oops")
    r = check_banking_integrity(session_factory=session_factory)
    assert r["passed"] is False
    assert len(r["problems"]) == 4


def test_detects_negative_balance(session_factory):
    with session_factory() as db:
        db.execute(text("PRAGMA ignore_check_constraints = ON"))
        db.execute(text("UPDATE accounts SET balance = -5 WHERE account_number = '1001'"))
        db.commit()
    r = check_banking_integrity(session_factory=session_factory)
    assert r["passed"] is False and "negative balance" in r["problems"][0]


def test_stuck_pending_transfers_are_counted_but_do_not_fail_the_check(session_factory):
    old = datetime.now(timezone.utc) - timedelta(minutes=10)
    make_transfer(session_factory, "old", created_at=old)
    make_transfer(session_factory, "new")
    r = check_banking_integrity(session_factory=session_factory)
    assert r["passed"] is True
    assert r["pending_count"] == 2 and r["stuck_pending_count"] == 1


def test_balances_reconcile_after_normal_processing(session_factory):
    snap = take_integrity_snapshot(session_factory)
    for key in ("a", "b", "c"):
        settle(session_factory, make_transfer(session_factory, key, "20.00"))
    r = check_banking_integrity(snap, session_factory=session_factory)
    assert r["passed"] and r["snapshot_used"] is True


def test_failed_transfers_do_not_change_balances(session_factory):
    snap = take_integrity_snapshot(session_factory)
    settle(session_factory, make_transfer(session_factory, "big", "99999.00"))  # insufficient funds
    assert check_banking_integrity(snap, session_factory=session_factory)["passed"]


def test_detects_a_double_deduction(session_factory):
    snap = take_integrity_snapshot(session_factory)
    settle(session_factory, make_transfer(session_factory, "a", "20.00"))
    with session_factory() as db:  # simulate a bug that deducts a second time
        db.query(Account).filter_by(account_number="1001").one().balance -= Decimal("20.00")
        db.commit()
    r = check_banking_integrity(snap, session_factory=session_factory)
    assert r["passed"] is False
    assert "1001" in r["problems"][0]


def test_detects_money_created_from_nothing(session_factory):
    snap = take_integrity_snapshot(session_factory)
    with session_factory() as db:
        db.query(Account).filter_by(account_number="2001").one().balance += Decimal("50.00")
        db.commit()
    assert check_banking_integrity(snap, session_factory=session_factory)["passed"] is False


def test_health_check_transfers_do_not_disturb_reconciliation(session_factory):
    add_test_accounts(session_factory)
    snap = take_integrity_snapshot(session_factory)
    submit_health_check_transfer(session_factory)
    PaymentWorker(session_factory).run_once()
    assert check_banking_integrity(snap, session_factory=session_factory)["passed"]


def test_earlier_settled_transfers_are_not_counted_twice(session_factory):
    settle(session_factory, make_transfer(session_factory, "before", "30.00"))
    snap = take_integrity_snapshot(session_factory)  # taken after it settled
    settle(session_factory, make_transfer(session_factory, "after", "10.00"))
    assert check_banking_integrity(snap, session_factory=session_factory)["passed"]


def test_invalid_snapshot_is_rejected(session_factory):
    for bad in ({}, {"balances": 1, "settled_ids": []}, "nope"):
        r = check_banking_integrity(bad, session_factory=session_factory)
        assert r["ok"] is False and r["error_code"] == "INVALID_SNAPSHOT"