import uuid
from decimal import Decimal

import pytest

from banking.models import Account
from banking.services.transactions import process_transfer
from banking.services.config import set_config


def account_id(api, headers):
    return api.get("/accounts", headers=headers).json()[0]["id"]


def send(api, headers, sender_id, to="2001", amount="50.00", key="key-1"):
    return api.post(
        "/transfers",
        json={"sender_account_id": sender_id, "receiver_account_number": to, "amount": amount},
        headers={**headers, "Idempotency-Key": key},
    )


def balance(session_factory, number):
    with session_factory() as db:
        return db.query(Account).filter_by(account_number=number).one().balance


def test_transfer_is_saved_as_pending(api, headers_for, session_factory):
    h = headers_for("ali")
    r = send(api, h, account_id(api, h))
    assert r.status_code == 201
    assert r.json()["status"] == "pending"
    assert balance(session_factory, "1001") == Decimal("500.00")  # money has not moved yet


def test_same_key_same_transfer_returns_original(api, headers_for):
    h = headers_for("ali")
    sid = account_id(api, h)
    first = send(api, h, sid)
    second = send(api, h, sid)
    assert second.status_code == 200
    assert second.json()["id"] == first.json()["id"]


def test_same_key_different_amount_is_conflict(api, headers_for):
    h = headers_for("ali")
    sid = account_id(api, h)
    send(api, h, sid, amount="50.00")
    assert send(api, h, sid, amount="60.00").status_code == 409


def test_insufficient_funds_rejected(api, headers_for):
    h = headers_for("ali")
    assert send(api, h, account_id(api, h), amount="9999.00").status_code == 400


def test_cannot_send_from_someone_elses_account(api, headers_for):
    sara_account = account_id(api, headers_for("sara"))
    assert send(api, headers_for("ali"), sara_account, to="1001").status_code == 404


def test_unknown_receiver(api, headers_for):
    h = headers_for("ali")
    assert send(api, h, account_id(api, h), to="0000").status_code == 404


def test_cannot_send_to_same_account(api, headers_for):
    h = headers_for("ali")
    assert send(api, h, account_id(api, h), to="1001").status_code == 400


@pytest.mark.parametrize("amount", ["0", "-5", "10.123"])
def test_invalid_amount(api, headers_for, amount):
    h = headers_for("ali")
    assert send(api, h, account_id(api, h), amount=amount).status_code == 422


def test_missing_idempotency_key(api, headers_for):
    h = headers_for("ali")
    r = api.post(
        "/transfers",
        json={"sender_account_id": account_id(api, h), "receiver_account_number": "2001", "amount": "5"},
        headers=h,
    )
    assert r.status_code == 422


def test_processing_moves_money(api, headers_for, session_factory):
    h = headers_for("ali")
    txn_id = send(api, h, account_id(api, h), amount="50.00").json()["id"]
    with session_factory() as db:
        txn = process_transfer(db, uuid.UUID(txn_id))
    assert txn.status == "successful"
    assert balance(session_factory, "1001") == Decimal("450.00")
    assert balance(session_factory, "2001") == Decimal("350.00")


def test_processing_twice_never_deducts_twice(api, headers_for, session_factory):
    h = headers_for("ali")
    txn_id = uuid.UUID(send(api, h, account_id(api, h), amount="50.00").json()["id"])
    for _ in range(2):
        with session_factory() as db:
            process_transfer(db, txn_id)
    assert balance(session_factory, "1001") == Decimal("450.00")
    assert balance(session_factory, "2001") == Decimal("350.00")


def test_second_transfer_fails_when_funds_run_out(api, headers_for, session_factory):
    h = headers_for("ali")
    sid = account_id(api, h)
    # Both are accepted (balance 500), but only one can really be paid
    first = uuid.UUID(send(api, h, sid, amount="400.00", key="a-1").json()["id"])
    second = uuid.UUID(send(api, h, sid, amount="400.00", key="a-2").json()["id"])
    with session_factory() as db:
        assert process_transfer(db, first).status == "successful"
    with session_factory() as db:
        failed = process_transfer(db, second)
    assert failed.status == "failed"
    assert failed.failure_reason == "Insufficient funds"
    assert balance(session_factory, "1001") == Decimal("100.00")
    assert balance(session_factory, "2001") == Decimal("700.00")
def test_transfer_respects_configured_maximum(api, headers_for, session_factory):
    h = headers_for("ali")
    sid = account_id(api, h)

    result = set_config(
        "transfer_max_amount",
        100,
        session_factory=session_factory,
    )
    assert result["ok"] is True

    # 100.01 is above the configured maximum.
    response = send(api, h, sid, amount="100.01", key="over-limit")

    assert response.status_code == 400
    assert "maximum allowed amount" in response.json()["detail"]


def test_transfer_at_configured_maximum_is_accepted(
    api,
    headers_for,
    session_factory,
):
    h = headers_for("ali")
    sid = account_id(api, h)

    set_config(
        "transfer_max_amount",
        100,
        session_factory=session_factory,
    )

    response = send(api, h, sid, amount="100.00", key="at-limit")

    assert response.status_code == 201
    assert response.json()["status"] == "pending"