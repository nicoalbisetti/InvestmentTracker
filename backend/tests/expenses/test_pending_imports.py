from datetime import date

from app.expenses.models import ExpAccount, ExpImportBatch
from app.expenses.services.pending import pending_statements

D = date
_n = [0]


def acct(db, kind="bank", **kw):
    a = ExpAccount(name=kw.pop("name", "A"), institution="X", country="BR", kind=kind, currency="BRL", **kw)
    db.add(a); db.commit(); return a


def batch(db, a, start=None, end=None, period=None):
    _n[0] += 1
    db.add(ExpImportBatch(account_id=a.id, file_hash=f"h{_n[0]}", parser_key="x", period_start=start, period_end=end,
                          statement_period=period, status="confirmed"))
    db.commit()


def test_bank_missing_months_from_opened_on(db):
    a = acct(db, opened_on=D(2026, 1, 1))
    batch(db, a, D(2026, 1, 2), D(2026, 6, 30))
    batch(db, a, D(2026, 7, 3), D(2026, 7, 21))  # julio incompleto: no cuenta
    r = pending_statements(db, D(2026, 10, 30))["accounts"][0]
    assert r["missing"] == ["2026-07", "2026-08", "2026-09"] and r["current_month"] == "2026-10"


def test_gap_in_the_middle_is_detected(db):
    a = acct(db, opened_on=D(2026, 1, 1))
    batch(db, a, D(2026, 1, 1), D(2026, 2, 28))
    batch(db, a, D(2026, 4, 1), D(2026, 4, 30))
    assert pending_statements(db, D(2026, 5, 10))["accounts"][0]["missing"] == ["2026-03"]


def test_card_uses_statement_period_and_ignores_months_before_opened_on(db):
    a = acct(db, kind="credit_card", opened_on=D(2026, 1, 1))
    for p in ("2025-12", "2026-01", "2026-03"):
        batch(db, a, period=p)
    r = pending_statements(db, D(2026, 5, 10))
    assert r["accounts"][0]["missing"] == ["2026-02", "2026-04"]
    assert r["pending_accounts"] == 1 and r["pending_statements"] == 2


def test_skips_accounts_without_statements_or_start(db):
    acct(db, name="no", has_statements=False, opened_on=D(2026, 1, 1))
    acct(db, name="sin-fecha")
    a = acct(db, name="sin-alta")
    batch(db, a, D(2026, 3, 1), D(2026, 3, 31))
    names = [x["name"] for x in pending_statements(db, D(2026, 5, 10))["accounts"]]
    assert names == ["sin-alta"]  # sin opened_on arranca en el primer extracto


def test_endpoint_and_opened_on_in_account_api(client, db):
    a = acct(db, opened_on=D(2026, 1, 1))
    assert client.get(f"/api/expenses/accounts/{a.id}").json()["opened_on"] == "2026-01-01"
    r = client.patch(f"/api/expenses/accounts/{a.id}", json={"opened_on": "2026-02-01"})
    assert r.json()["opened_on"] == "2026-02-01"
    assert client.get("/api/expenses/imports/pending").status_code == 200


def test_months_marked_empty_are_not_pending(db):
    from app.expenses.services.pending import mark_empty, unmark_empty
    a = acct(db, kind="credit_card", opened_on=D(2026, 1, 1))
    batch(db, a, period="2026-01")
    batch(db, a, period="2026-04")
    assert mark_empty(db, a.id, ["2026-02", "2026-03", "2026-02"]) == ["2026-02", "2026-03"]
    r = pending_statements(db, D(2026, 5, 10))
    assert r["accounts"][0]["missing"] == [] and r["accounts"][0]["empty_months"] == ["2026-02", "2026-03"]
    assert r["pending_statements"] == 0
    unmark_empty(db, a.id, "2026-03")
    assert pending_statements(db, D(2026, 5, 10))["accounts"][0]["missing"] == ["2026-03"]


def test_bank_partial_month_can_be_marked_empty(db):
    from app.expenses.services.pending import mark_empty
    a = acct(db, opened_on=D(2026, 1, 1))
    batch(db, a, D(2026, 1, 12), D(2026, 10, 15))  # sin movimientos al principio de enero ni después del 15/10
    assert pending_statements(db, D(2026, 11, 20))["accounts"][0]["missing"] == ["2026-01", "2026-10"]
    mark_empty(db, a.id, ["2026-01", "2026-10"])
    assert pending_statements(db, D(2026, 11, 20))["accounts"][0]["missing"] == []


def test_empty_period_endpoints(client, db):
    a = acct(db, opened_on=D(2026, 1, 1))
    r = client.post("/api/expenses/imports/pending/empty", json={"account_id": a.id, "periods": ["2026-02"]})
    assert r.status_code == 200 and r.json()["empty_months"] == ["2026-02"]
    assert client.post("/api/expenses/imports/pending/empty", json={"account_id": a.id, "periods": ["2026-13"]}).status_code == 422
    assert client.post("/api/expenses/imports/pending/empty", json={"account_id": 999, "periods": ["2026-02"]}).status_code == 404
    pend = client.get("/api/expenses/imports/pending").json()["accounts"][0]
    assert "2026-02" not in pend["missing"] and pend["empty_months"] == ["2026-02"]
    assert client.delete(f"/api/expenses/imports/pending/empty/{a.id}/2026-02").status_code == 200
    assert "2026-02" in client.get("/api/expenses/imports/pending").json()["accounts"][0]["missing"]
