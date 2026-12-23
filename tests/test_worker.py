import uuid
from decimal import Decimal

from sqlalchemy.exc import OperationalError

from banking.models import Account, Transaction, User
from worker.worker import PaymentWorker
from banking.services.config import set_config


def send(api, headers, key, amount="50.00"):
    sender_id = api.get("/accounts", headers=headers).json()[0]["id"]
    r = api.post(
        "/transfers",
        json={"sender_account_id": sender_id, "receiver_account_number": "2001", "amount": amount},
        headers={**headers, "Idempotency-Key": key},
    )
    assert r.status_code == 201
    return uuid.UUID(r.json()["id"])


def balance(session_factory, number):
    with session_factory() as db:
        return db.query(Account).filter_by(account_number=number).one().balance


def status_of(session_factory, txn_id):
    with session_factory() as db:
        return db.get(Transaction, txn_id).status


def test_worker_processes_pending_transfers(api, headers_for, session_factory):
    h = headers_for("ali")
    a = send(api, h, "k1")
    b = send(api, h, "k2")
    assert PaymentWorker(session_factory).run_once() == 2
    assert status_of(session_factory, a) == "successful"
    assert status_of(session_factory, b) == "successful"
    assert balance(session_factory, "1001") == Decimal("400.00")
    assert balance(session_factory, "2001") == Decimal("400.00")


def test_running_again_changes_nothing(api, headers_for, session_factory):
    send(api, headers_for("ali"), "k1")
    worker = PaymentWorker(session_factory)
    assert worker.run_once() == 1
    assert worker.run_once() == 0
    assert balance(session_factory, "1001") == Decimal("450.00")


def test_recovers_after_crash_without_double_deduction(api, headers_for, session_factory, monkeypatch):
    txn_id = send(api, headers_for("ali"), "k1")

    def crash(db, transaction_id):
        raise RuntimeError("worker crashed")

    monkeypatch.setattr("worker.worker.process_transfer", crash)
    assert PaymentWorker(session_factory).run_once() == 0  # the crash
    assert status_of(session_factory, txn_id) == "pending"
    monkeypatch.undo()

    assert PaymentWorker(session_factory).run_once() == 1  # a restarted worker
    assert status_of(session_factory, txn_id) == "successful"
    assert balance(session_factory, "1001") == Decimal("450.00")  # deducted once
    assert balance(session_factory, "2001") == Decimal("350.00")


def test_always_failing_transfer_is_marked_failed(api, headers_for, session_factory, monkeypatch):
    txn_id = send(api, headers_for("ali"), "k1")

    def crash(db, transaction_id):
        raise RuntimeError("bad data")

    monkeypatch.setattr("worker.worker.process_transfer", crash)
    worker = PaymentWorker(session_factory, max_attempts=3)
    for _ in range(3):
        worker.run_once()
    assert status_of(session_factory, txn_id) == "failed"
    with session_factory() as db:
        assert db.get(Transaction, txn_id).failure_reason == "Processing error"
    assert balance(session_factory, "1001") == Decimal("500.00")


def test_database_error_is_not_counted_against_the_transfer(api, headers_for, session_factory, monkeypatch):
    txn_id = send(api, headers_for("ali"), "k1")

    def db_down(db, transaction_id):
        raise OperationalError("SELECT 1", {}, Exception("database down"))

    monkeypatch.setattr("worker.worker.process_transfer", db_down)
    worker = PaymentWorker(session_factory)
    try:
        worker.run_once()
        raised = False
    except OperationalError:
        raised = True
    assert raised
    assert worker._attempts == {}
    assert status_of(session_factory, txn_id) == "pending"


def test_test_transfers_are_processed_without_touching_demo_balances(session_factory):
    with session_factory() as db:
        ali = db.query(User).filter_by(username="ali").one()
        a = Account(user_id=ali.id, account_number="9101", balance=Decimal("100.00"), is_test=True)
        b = Account(user_id=ali.id, account_number="9102", balance=Decimal("0.00"), is_test=True)
        db.add_all([a, b])
        db.flush()
        txn = Transaction(
            idempotency_key="hc-1", sender_account_id=a.id,
            receiver_account_id=b.id, amount=Decimal("1.00"), is_test=True,
        )
        db.add(txn)
        db.commit()
        txn_id = txn.id
    assert PaymentWorker(session_factory).run_once() == 1
    assert status_of(session_factory, txn_id) == "successful"
    assert balance(session_factory, "9101") == Decimal("99.00")
    assert balance(session_factory, "1001") == Decimal("500.00")
    assert balance(session_factory, "2001") == Decimal("300.00")
def test_worker_reads_versioned_batch_size_dynamically(
    api,
    headers_for,
    session_factory,
):
    h = headers_for("ali")

    send(api, h, "batch-1")
    send(api, h, "batch-2")

    set_config(
        "worker_batch_size",
        1,
        session_factory=session_factory,
    )

    worker = PaymentWorker(session_factory)

    # First setting: only one pending transfer is fetched.
    assert len(worker.fetch_pending_ids()) == 1

    # Change the setting without recreating the worker.
    set_config(
        "worker_batch_size",
        2,
        session_factory=session_factory,
    )

    # The same worker now reads the new value.
    assert len(worker.fetch_pending_ids()) == 2


def test_worker_reads_versioned_poll_interval(
    api,
    session_factory,
):
    set_config(
        "worker_poll_interval_seconds",
        3.5,
        session_factory=session_factory,
    )

    worker = PaymentWorker(session_factory)

    assert worker._get_poll_interval() == 3.5


def test_explicit_worker_batch_size_override(
    api,
    headers_for,
    session_factory,
):
    h = headers_for("ali")

    send(api, h, "override-1")
    send(api, h, "override-2")

    # An explicit constructor value still takes priority.
    worker = PaymentWorker(
        session_factory,
        batch_size=1,
    )

    assert len(worker.fetch_pending_ids()) == 1