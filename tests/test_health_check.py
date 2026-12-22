import uuid
from decimal import Decimal

import pytest

from banking.models import Account, Transaction, User
from banking.services.health_check import (
    HEALTH_CHECK_AMOUNT,
    get_health_check_transfer,
    run_worker_health_check,
    submit_health_check_transfer,
)
from banking.services.transactions import process_transfer
from worker.worker import PaymentWorker


def add_test_accounts(session_factory, first="1000.00", second="0.00"):
    with session_factory() as db:
        user = User(username="healthcheck", full_name="Health Check", password_hash="x")
        db.add(user)
        db.flush()
        db.add_all([
            Account(user_id=user.id, account_number="9001", balance=Decimal(first), is_test=True),
            Account(user_id=user.id, account_number="9002", balance=Decimal(second), is_test=True),
        ])
        db.commit()


def balance(session_factory, number):
    with session_factory() as db:
        return db.query(Account).filter_by(account_number=number).one().balance


@pytest.fixture
def with_test_accounts(session_factory):
    add_test_accounts(session_factory)
    return session_factory


def test_submit_queues_a_pending_test_transfer(with_test_accounts):
    r = submit_health_check_transfer(with_test_accounts)
    assert r["ok"] is True
    with with_test_accounts() as db:
        txn = db.get(Transaction, uuid.UUID(r["transaction_id"]))
        assert txn.status == "pending"
        assert txn.is_test is True
        assert txn.amount == HEALTH_CHECK_AMOUNT
        assert txn.idempotency_key.startswith("hc-")


def test_each_submit_is_a_new_transfer(with_test_accounts):
    a = submit_health_check_transfer(with_test_accounts)["transaction_id"]
    b = submit_health_check_transfer(with_test_accounts)["transaction_id"]
    assert a != b


def test_the_richer_test_account_pays(session_factory):
    add_test_accounts(session_factory, first="0.00", second="500.00")
    r = submit_health_check_transfer(session_factory)
    with session_factory() as db:
        txn = db.get(Transaction, uuid.UUID(r["transaction_id"]))
        sender = db.get(Account, txn.sender_account_id)
        assert sender.account_number == "9002"


def test_needs_two_test_accounts(session_factory):
    r = submit_health_check_transfer(session_factory)
    assert r["ok"] is False and r["error_code"] == "NO_TEST_ACCOUNTS"


def test_refuses_when_test_accounts_are_empty(session_factory):
    add_test_accounts(session_factory, first="0.50", second="0.00")
    r = submit_health_check_transfer(session_factory)
    assert r["ok"] is False and r["error_code"] == "INSUFFICIENT_TEST_FUNDS"


def test_processing_moves_only_test_money(with_test_accounts):
    submit_health_check_transfer(with_test_accounts)
    PaymentWorker(with_test_accounts).run_once()
    assert balance(with_test_accounts, "9001") == Decimal("999.00")
    assert balance(with_test_accounts, "9002") == Decimal("1.00")
    assert balance(with_test_accounts, "1001") == Decimal("500.00")  # demo accounts untouched
    assert balance(with_test_accounts, "2001") == Decimal("300.00")


def test_same_duplicate_protection_as_normal_transfers(with_test_accounts):
    txn_id = uuid.UUID(submit_health_check_transfer(with_test_accounts)["transaction_id"])
    for _ in range(2):
        with with_test_accounts() as db:
            process_transfer(db, txn_id)
    assert balance(with_test_accounts, "9001") == Decimal("999.00")
    assert balance(with_test_accounts, "9002") == Decimal("1.00")


def test_health_check_transfers_are_invisible_to_customers(api, with_test_accounts, headers_for):
    submit_health_check_transfer(with_test_accounts)
    PaymentWorker(with_test_accounts).run_once()
    h = headers_for("ali")
    assert api.get("/transactions", headers=h).json() == []
    assert [a["account_number"] for a in api.get("/accounts", headers=h).json()] == ["1001"]


def test_result_goes_from_pending_to_verified(with_test_accounts):
    txn_id = submit_health_check_transfer(with_test_accounts)["transaction_id"]
    pending = get_health_check_transfer(txn_id, with_test_accounts)
    assert pending["status"] == "pending" and pending["processed"] is False and pending["verified"] is False
    PaymentWorker(with_test_accounts).run_once()
    done = get_health_check_transfer(txn_id, with_test_accounts)
    assert done["status"] == "successful" and done["processed"] is True and done["verified"] is True


def test_cannot_read_ordinary_transactions(with_test_accounts):
    with with_test_accounts() as db:
        a = db.query(Account).filter_by(account_number="1001").one()
        b = db.query(Account).filter_by(account_number="2001").one()
        txn = Transaction(idempotency_key="k1", sender_account_id=a.id, receiver_account_id=b.id, amount=Decimal("5"))
        db.add(txn)
        db.commit()
        ordinary_id = str(txn.id)
    assert get_health_check_transfer(ordinary_id, with_test_accounts)["error_code"] == "NOT_FOUND"
    assert get_health_check_transfer(str(uuid.uuid4()), with_test_accounts)["error_code"] == "NOT_FOUND"
    assert get_health_check_transfer("not-an-id", with_test_accounts)["error_code"] == "INVALID_ID"


def test_healthy_when_the_worker_processes_the_transfer(with_test_accounts):
    worker = PaymentWorker(with_test_accounts)
    result = run_worker_health_check(
        session_factory=with_test_accounts, sleep=lambda seconds: worker.run_once()
    )
    assert result["service"] == "payment-worker"
    assert result["healthy"] is True and result["status"] == "running"
    assert result["transaction_id"]


def test_unhealthy_when_nothing_processes_the_transfer(with_test_accounts):
    result = run_worker_health_check(timeout_seconds=0, session_factory=with_test_accounts)
    assert result["healthy"] is False and result["status"] == "not_processing"
    # the check never processes the transfer itself, so it stays queued
    assert get_health_check_transfer(result["transaction_id"], with_test_accounts)["status"] == "pending"
    assert balance(with_test_accounts, "9001") == Decimal("1000.00")


def test_unhealthy_when_the_transfer_fails(with_test_accounts):
    worker = PaymentWorker(with_test_accounts)

    def drain_then_process(seconds):
        with with_test_accounts() as db:
            db.query(Account).filter_by(account_number="9001").one().balance = Decimal("0.00")
            db.commit()
        worker.run_once()

    result = run_worker_health_check(session_factory=with_test_accounts, sleep=drain_then_process)
    assert result["healthy"] is False and result["status"] == "transfer_failed"


def test_check_is_unavailable_without_test_accounts(session_factory):
    result = run_worker_health_check(session_factory=session_factory)
    assert result["healthy"] is False and result["status"] == "check_unavailable"


def test_check_never_raises_even_if_the_database_is_down():
    def broken():
        raise RuntimeError("database down")

    result = run_worker_health_check(session_factory=broken)
    assert result["healthy"] is False and result["status"] == "unknown"