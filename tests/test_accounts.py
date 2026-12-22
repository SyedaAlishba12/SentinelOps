import uuid


def test_list_shows_only_own_accounts(api, headers_for):
    r = api.get("/accounts", headers=headers_for("ali"))
    assert r.status_code == 200
    assert [a["account_number"] for a in r.json()] == ["1001"]


def test_view_own_account(api, headers_for):
    h = headers_for("ali")
    account_id = api.get("/accounts", headers=h).json()[0]["id"]
    r = api.get(f"/accounts/{account_id}", headers=h)
    assert r.status_code == 200
    assert r.json()["balance"] == "500.00"


def test_cannot_view_someone_elses_account(api, headers_for):
    sara_account = api.get("/accounts", headers=headers_for("sara")).json()[0]["id"]
    r = api.get(f"/accounts/{sara_account}", headers=headers_for("ali"))
    assert r.status_code == 404


def test_unknown_account(api, headers_for):
    r = api.get(f"/accounts/{uuid.uuid4()}", headers=headers_for("ali"))
    assert r.status_code == 404


def test_accounts_need_token(api):
    assert api.get("/accounts").status_code == 401