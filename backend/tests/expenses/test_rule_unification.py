from datetime import date

from app.expenses.models import ExpAccount, ExpCategory, ExpRule, ExpTransaction
from app.expenses.services import rule_suggest as rs
from app.expenses.services.normalize import normalize_merchant

_n = [0]

CAMUZZI = {
    338: "WWWCAMUZZIGASPAMPEANA",
    597: "PAGODESERVICIOCAMUZZIGASPAMPEANA",
    522: "COMPRACONTARJETADEDEBITOWWWCAMUZZIGASPAMPEANATARJNRO",
    311: "PAGODESERVICIOSGASPAMPEANA2965",
    591: "GASPAMPEANA",
}


def acct(db):
    a = ExpAccount(name="A", institution="X", country="BR", kind="bank", currency="BRL")
    db.add(a); db.commit()
    return a


def cat(db, name):
    return db.query(ExpCategory).filter_by(name=name).one().id


def pending(db, a, desc, amount=-10.0, source="default", review=True, rule_id=None, kind=None, category_id=None):
    _n[0] += 1
    t = ExpTransaction(account_id=a.id, date=date(2026, 1, 5), description_raw=desc,
                       merchant_normalized=normalize_merchant(desc), amount=amount, amount_brl=amount, currency="BRL",
                       kind=kind or ("expense" if amount < 0 else "income"), classification_source=source,
                       needs_review=review, rule_id=rule_id, category_id=category_id, dedup_hash=f"u{_n[0]}")
    db.add(t); db.commit()
    return t


def rule(pattern, *, id=None, category=1, kind="expense", sign="negative", field="merchant_normalized",
         priority=50, origin="manual", active=True, account_id=None):
    return ExpRule(id=id, pattern=pattern, field=field, amount_sign=sign, set_kind=kind, set_category_id=category,
                   priority=priority, origin=origin, active=active, account_id=account_id)


def camuzzi_rules(**kw):
    return [rule(f"^{k}$", id=i, **kw) for i, k in CAMUZZI.items()]


# ---------- Task 1: lógica pura ----------
def test_literal_core_strips_anchors_and_rejects_regex():
    assert rs.literal_core("^WWWCAMUZZIGASPAMPEANA$") == "WWWCAMUZZIGASPAMPEANA"
    assert rs.literal_core(r"^FOO.*BAR$") is None


def test_unified_pattern_camuzzi_uses_alternation():
    import re
    rules = sorted(camuzzi_rules(), key=lambda r: r.id)
    p = rs.unified_pattern(rules)
    assert "|" in p and p.count("^") == 5
    assert all(re.search(p, k, re.I) for k in CAMUZZI.values())


def test_unified_pattern_uses_shared_fragment_when_long():
    rules = [rule("^WWWCAMUZZIGASPAMPEANA$", id=1), rule("^PAGODESERVICIOCAMUZZIGASPAMPEANA$", id=2)]
    assert rs.unified_pattern(rules) == "CAMUZZIGASPAMPEANA"


def test_extend_pattern_adds_branch_once():
    import re
    p = rs.extend_pattern("^WWWCAMUZZI$", "PAGOCAMUZZI")
    assert re.search(p, "WWWCAMUZZI", re.I) and re.search(p, "PAGOCAMUZZI", re.I)
    assert rs.extend_pattern(p, "PAGOCAMUZZI") == p


def test_find_candidates_ignores_short_fragments():
    rules = [rule("^GAS$", id=1), rule("^GASTON$", id=2), rule("^WWWCAMUZZIGASPAMPEANA$", id=3)]
    common = dict(field="merchant_normalized", amount_sign="negative", kind="expense", category_id=1)
    assert rs.find_candidates(rules, key="GASTRONOMIAXYZ", **common) == []
    got = rs.find_candidates(rules, key="PAGODESERVICIOCAMUZZIGASPAMPEANA", **common)
    assert [r.id for r in got] == [3]


def test_group_rules_respects_signature():
    base = camuzzi_rules()
    other_cat = rule("^PAGOCAMUZZIGASPAMPEANA$", id=900, category=2)
    inactive = rule("^XCAMUZZIGASPAMPEANA$", id=901, active=False)
    seed = rule("^YCAMUZZIGASPAMPEANA$", id=902, origin="seed")
    groups = rs.group_rules(base + [other_cat, inactive, seed])
    assert [sorted(r.id for r in g) for g in groups] == [sorted(CAMUZZI)]


# ---------- Task 2: conflictos ----------
def two_cats(db):
    ids = [c.id for c in db.query(ExpCategory).order_by(ExpCategory.id).limit(3)]
    return ids[0], ids[1], ids[2]


def test_conflicts_flags_manual_and_other_rule(db):
    from app.expenses.services.rule_suggest import check_conflicts
    a = acct(db); c1, c2, c3 = two_cats(db)
    r2 = rule("^CAMUZZIOTRO$", category=c2, priority=10); db.add(r2); db.commit()
    pending(db, a, "CAMUZZI GAS UNO", source="manual", review=False, category_id=c1)
    pending(db, a, "CAMUZZI GAS DOS", source="rule", review=False, rule_id=r2.id, category_id=c2)
    probe = rule("CAMUZZI", category=c3, priority=50)
    rep = check_conflicts(db, probe)
    assert rep["manual"]["count"] == 1
    assert [o["rule_id"] for o in rep["other_rules"]] == [r2.id]
    assert rep["shadowed_by"] == [r2.id]


def test_conflicts_ignore_replaced_rules_and_same_classification(db):
    from app.expenses.services.rule_suggest import check_conflicts
    a = acct(db); c1, c2, _ = two_cats(db)
    r2 = rule("^CAMUZZIOTRO$", category=c2); db.add(r2); db.commit()
    pending(db, a, "CAMUZZI GAS UNO", source="manual", review=False, category_id=c1)
    pending(db, a, "CAMUZZI GAS DOS", source="rule", review=False, rule_id=r2.id, category_id=c2)
    rep = check_conflicts(db, rule("CAMUZZI", category=c1), replaces=[r2.id])
    assert rep["manual"]["count"] == 0 and rep["other_rules"] == [] and rep["shadowed_by"] == []


def test_conflicts_lost(db):
    from app.expenses.services.rule_suggest import check_conflicts
    a = acct(db); c1, c2, _ = two_cats(db)
    old = rule("^OTROCOMERCIO$", category=c1); db.add(old); db.commit()
    pending(db, a, "OTRO COMERCIO", source="rule", review=False, rule_id=old.id, category_id=c1)
    rep = check_conflicts(db, rule("CAMUZZI", category=c1), replaces=[old.id])
    assert rep["lost"]["count"] == 1


def test_preview_endpoint_returns_conflicts(db, client):
    a = acct(db); c1, _, _ = two_cats(db)
    pending(db, a, "CAMUZZI GAS UNO")
    r = client.post("/api/expenses/rules/preview", json={
        "pattern": "CAMUZZI", "set_kind": "expense", "set_category_id": c1, "amount_sign": "negative"})
    assert r.status_code == 200
    body = r.json()
    assert body["count"] == 1 and body["conflicts"]["manual"]["count"] == 0


# ---------- Task 3: sugerir / ampliar al clasificar ----------
def existing_camuzzi(db, category):
    r = rule("^WWWCAMUZZIGASPAMPEANA$", category=category); db.add(r); db.commit()
    return r


def test_suggest_returns_existing_rule_candidate(db, client):
    a = acct(db); c1, c2, _ = two_cats(db)
    r = existing_camuzzi(db, c1)
    t = pending(db, a, "PAGO DE SERVICIO CAMUZZI GAS PAMPEANA")
    resp = client.post("/api/expenses/rules/suggest", json={"tx_id": t.id, "kind": "expense", "category_id": c1})
    assert resp.status_code == 200
    body = resp.json()
    assert [c["rule"]["id"] for c in body["candidates"]] == [r.id]
    import re
    assert re.search(body["candidates"][0]["proposed_pattern"], body["key"], re.I)
    assert re.search(body["candidates"][0]["proposed_pattern"], "WWWCAMUZZIGASPAMPEANA", re.I)
    assert "manual" in body["new_rule_conflicts"]


def test_suggest_no_candidate_for_different_category_or_field(db, client):
    a = acct(db); c1, c2, _ = two_cats(db)
    existing_camuzzi(db, c1)
    db.add(rule("^PAGODESERVICIOCAMUZZIGASPAMPEANA$", category=c2, field="description_raw")); db.commit()
    t = pending(db, a, "PAGO DE SERVICIO CAMUZZI GAS PAMPEANA")
    resp = client.post("/api/expenses/rules/suggest", json={"tx_id": t.id, "kind": "expense", "category_id": c2})
    assert resp.json()["candidates"] == []


def test_patch_extend_rule_id_extends_instead_of_creating(db, client):
    import re
    a = acct(db); c1, _, _ = two_cats(db)
    r = existing_camuzzi(db, c1)
    t = pending(db, a, "PAGO DE SERVICIO CAMUZZI GAS PAMPEANA")
    other = pending(db, a, "PAGO DE SERVICIO CAMUZZI GAS PAMPEANA")
    before = db.query(ExpRule).count()
    resp = client.patch(f"/api/expenses/transactions/{t.id}", json={"category_id": c1, "kind": "expense", "extend_rule_id": r.id})
    assert resp.status_code == 200 and resp.json()["rule_applied_to"] == 1
    db.expire_all()
    assert db.query(ExpRule).count() == before
    assert re.search(db.get(ExpRule, r.id).pattern, rs_key(t), re.I)
    assert db.get(ExpTransaction, t.id).classification_source == "manual"
    assert db.get(ExpTransaction, other.id).rule_id == r.id


def rs_key(t):
    from app.expenses.services.normalize import match_key
    return match_key(t.merchant_normalized or t.description_raw)


def test_patch_extend_seed_rule_is_409(db, client):
    a = acct(db); c1, _, _ = two_cats(db)
    r = rule("^WWWCAMUZZIGASPAMPEANA$", category=c1, origin="seed"); db.add(r); db.commit()
    t = pending(db, a, "PAGO DE SERVICIO CAMUZZI GAS PAMPEANA")
    resp = client.patch(f"/api/expenses/transactions/{t.id}", json={"category_id": c1, "extend_rule_id": r.id})
    assert resp.status_code == 409


# ---------- Task 4: grupos y unificación ----------
def seed_camuzzi(db, category, **kw):
    rs_ = camuzzi_rules(category=category, **kw)
    for r in rs_:
        db.add(r)
    db.commit()
    return rs_


def test_similar_groups_camuzzi(db, client):
    import re
    c1, c2, _ = two_cats(db)
    seed_camuzzi(db, c1, priority=50)
    db.add_all([rule("^SUPERMERCADOCHINO$", id=700, category=c2), rule("^ZZCAMUZZIGASPAMPEANA$", id=701, category=c1, origin="seed"),
                rule("^QQCAMUZZIGASPAMPEANA$", id=702, category=c1, active=False)]); db.commit()
    groups = client.get("/api/expenses/rules/similar-groups").json()
    assert len(groups) == 1
    g = groups[0]
    assert sorted(g["rule_ids"]) == sorted(CAMUZZI) and g["priority"] == 50
    assert all(re.search(g["proposed_pattern"], k, re.I) for k in CAMUZZI.values())


def test_unify_replaces_rules_and_repoints_transactions(db, client):
    a = acct(db); c1, _, _ = two_cats(db)
    seed_camuzzi(db, c1, priority=50)
    db.query(ExpRule).get(591).priority = 20; db.commit()
    t = pending(db, a, "CAMUZZI", source="rule", review=False, rule_id=338, category_id=c1)
    t.merchant_normalized = "WWW CAMUZZI GAS PAMPEANA"; db.commit()
    before = db.query(ExpRule).count()
    pattern = client.get("/api/expenses/rules/similar-groups").json()[0]["proposed_pattern"]
    resp = client.post("/api/expenses/rules/unify", json={"rule_ids": list(CAMUZZI), "pattern": pattern})
    assert resp.status_code == 200
    body = resp.json()
    db.expire_all()
    assert db.query(ExpRule).count() == before - 4
    assert sorted(body["deleted"]) == sorted(CAMUZZI) and body["rule"]["priority"] == 20
    assert db.get(ExpTransaction, t.id).rule_id == body["rule"]["id"]


def test_unify_rejects_seed_mixed_signature_and_stale_ids(db, client):
    c1, c2, _ = two_cats(db)
    seed_camuzzi(db, c1)
    db.add_all([rule("^SEEDCAMUZZIGASPAMPEANA$", id=800, category=c1, origin="seed"),
                rule("^OTRACATCAMUZZIGASPAMPEANA$", id=801, category=c2)]); db.commit()
    before = db.query(ExpRule).count()
    post = lambda ids: client.post("/api/expenses/rules/unify", json={"rule_ids": ids, "pattern": "CAMUZZIGASPAMPEANA"})
    assert post([338, 800]).status_code == 409
    assert post([338, 801]).status_code == 422
    assert post([338, 9999]).status_code == 404
    assert post([338]).status_code == 422
    assert db.query(ExpRule).count() == before


def test_unify_pattern_not_matching_original_sets_rule_id_null(db, client):
    a = acct(db); c1, _, _ = two_cats(db)
    seed_camuzzi(db, c1)
    t = pending(db, a, "OTRO COMERCIO", source="rule", review=False, rule_id=338, category_id=c1)
    resp = client.post("/api/expenses/rules/unify", json={"rule_ids": [338, 597], "pattern": "CAMUZZIGASPAMPEANA"})
    assert resp.status_code == 200
    db.expire_all()
    assert db.get(ExpTransaction, t.id).rule_id is None


# ---------- ruido genérico del banco (hallado con la base real) ----------
def test_bank_boilerplate_does_not_link_unrelated_merchants():
    rules = [rule("^COMPRACONTARJETADEDEBITOLACASIANATARJNRO$", id=1),
             rule("^COMPRACONTARJETADEDEBITOCABRALESSATARJNRO$", id=2),
             rule("^PAGODESERVICIOPERSONAL0002$", id=3), rule("^PAGODESERVICIOEDEASATAR$", id=4)]
    assert rs.group_rules(rules) == []
    common = dict(field="merchant_normalized", amount_sign="negative", kind="expense", category_id=1)
    assert rs.find_candidates(rules, key="COMPRACONTARJETADEDEBITOOTROCOMERCIOTARJNRO", **common) == []


def test_camuzzi_still_groups_after_stripping_boilerplate():
    groups = rs.group_rules(camuzzi_rules())
    assert [sorted(r.id for r in g) for g in groups] == [sorted(CAMUZZI)]


# ---------- hallazgos de la revisión final ----------
def test_unified_fragment_must_exist_in_every_original_key():
    import re
    rules = [rule("^SPOTIFYPWWWPREMIUMAR$", id=1), rule("^SPOTIFYPPREMIUMARG$", id=2)]
    p = rs.unified_pattern(rules)
    assert re.search(p, "SPOTIFYPWWWPREMIUMAR", re.I) and re.search(p, "SPOTIFYPPREMIUMARG", re.I)


def test_candidates_require_compatible_account_and_entity():
    common = dict(key="PAGODESERVICIOCAMUZZIGASPAMPEANA", field="merchant_normalized", amount_sign="negative",
                  kind="expense", category_id=1)
    scoped = rule("^WWWCAMUZZIGASPAMPEANA$", id=1, account_id=7)
    with_entity = rule("^WWWCAMUZZIGASPAMPEANA$", id=2); with_entity.set_entity_id = 5
    plain = rule("^WWWCAMUZZIGASPAMPEANA$", id=3)
    got = rs.find_candidates([scoped, with_entity, plain], account_id=8, entity_id=None, **common)
    assert [r.id for r in got] == [3]
    assert [r.id for r in rs.find_candidates([scoped], account_id=7, **common)] == [1]
    assert [r.id for r in rs.find_candidates([with_entity], entity_id=5, **common)] == [2]


def test_patch_extend_incompatible_rule_is_422(db, client):
    a = acct(db); c1, _, _ = two_cats(db)
    r = rule("^WWWCAMUZZIGASPAMPEANA$", category=c1, account_id=a.id + 1); db.add(r); db.commit()
    t = pending(db, a, "PAGO DE SERVICIO CAMUZZI GAS PAMPEANA")
    resp = client.patch(f"/api/expenses/transactions/{t.id}", json={"category_id": c1, "kind": "expense", "extend_rule_id": r.id})
    assert resp.status_code == 422


def test_unify_rejects_empty_pattern(db, client):
    c1, _, _ = two_cats(db)
    seed_camuzzi(db, c1)
    before = db.query(ExpRule).count()
    for bad in ("", "   "):
        assert client.post("/api/expenses/rules/unify", json={"rule_ids": [338, 597], "pattern": bad}).status_code == 422
    assert db.query(ExpRule).count() == before
