import uuid

from banking.models import Account, Transaction, User
from banking.services.security import hash_password
from banking.services.transactions import process_transfer


def send(api, headers, key, amount="10.00", to="2001"):
    sender_id = api.get("/accounts", headers=headers).json()[0]["id"]
    r = api.post(
        "/transfers",
        json={"sender_account_id": sender_id, "receiver_account_number": to, "amount": amount},
        headers={**headers, "Idempotency-Key": key},
    )
    assert r.status_code == 201
    return r.json()["id"]


def test_sender_and_receiver_both_see_it(api, headers_for):
    send(api, headers_for("ali"), "k1")
    ali = api.get("/transactions", headers=headers_for("ali")).json()
    sara = api.get("/transactions", headers=headers_for("sara")).json()
    assert len(ali) == 1 and len(sara) == 1
    assert ali[0]["direction"] == "sent"
    assert sara[0]["direction"] == "received"
    assert ali[0]["sender_account_number"] == "1001"
    assert ali[0]["receiver_account_number"] == "2001"
    assert ali[0]["status"] == "pending"


def test_newest_first(api, headers_for):
    h = headers_for("ali")
    for key in ("a", "b", "c"):
        send(api, h, key)
    times = [t["created_at"] for t in api.get("/transactions", headers=h).json()]
    assert times == sorted(times, reverse=True)


def test_pagination(api, headers_for):
    h = headers_for("ali")
    for key in ("a", "b", "c"):
        send(api, h, key)
    assert len(api.get("/transactions?limit=2", headers=h).json()) == 2
    assert len(api.get("/transactions?limit=2&offset=2", headers=h).json()) == 1


def test_status_filter(api, headers_for, session_factory):
    h = headers_for("ali")
    first = send(api, h, "a")
    send(api, h, "b")
    with session_factory() as db:
        process_transfer(db, uuid.UUID(first))
    assert len(api.get("/transactions?status=successful", headers=h).json()) == 1
    assert len(api.get("/transactions?status=pending", headers=h).json()) == 1
    assert api.get("/transactions?status=nonsense", headers=h).status_code == 422


def test_health_check_transfers_are_hidden(api, headers_for, session_factory):
    with session_factory() as db:
        ali = db.query(User).filter_by(username="ali").one()
        a = Account(user_id=ali.id, account_number="9101", is_test=True)
        b = Account(user_id=ali.id, account_number="9102", is_test=True)
        db.add_all([a, b])
        db.flush()
        txn = Transaction(
            idempotency_key="hc-1", sender_account_id=a.id,
            receiver_account_id=b.id, amount=1, is_test=True,
        )
        db.add(txn)
        db.commit()
        hidden_id = txn.id
    h = headers_for("ali")
    assert api.get("/transactions", headers=h).json() == []
    assert api.get(f"/transactions/{hidden_id}", headers=h).status_code == 404


def test_detail_of_own_transaction(api, headers_for):
    h = headers_for("ali")
    txn_id = send(api, h, "k1")
    r = api.get(f"/transactions/{txn_id}", headers=h)
    assert r.status_code == 200
    assert r.json()["id"] == txn_id


def test_cannot_see_someone_elses_transaction(api, headers_for, session_factory):
    txn_id = send(api, headers_for("ali"), "k1")
    with session_factory() as db:
        db.add(User(username="omar", full_name="Omar", password_hash=hash_password("demo1234")))
        db.commit()
    h = headers_for("omar")
    assert api.get("/transactions", headers=h).json() == []
    assert api.get(f"/transactions/{txn_id}", headers=h).status_code == 404


def test_history_needs_token(api):
    assert api.get("/transactions").status_code == 401