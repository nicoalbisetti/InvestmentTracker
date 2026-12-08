import re
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.expenses.db import get_exp_db
from app.expenses.models import ExpRule, ExpTransaction
from app.expenses.models.transaction import KINDS
from app.expenses.services import rule_suggest, rules as rules_svc
from app.expenses.services.normalize import match_key

router = APIRouter(prefix="/api/expenses/rules", tags=["expenses"])


class RuleIn(BaseModel):
    pattern: str
    set_kind: str
    priority: int = 100
    field: str = "merchant_normalized"
    amount_sign: str = "any"
    account_id: Optional[int] = None
    set_category_id: Optional[int] = None
    set_entity_id: Optional[int] = None
    set_merchant: Optional[str] = None
    set_needs_review: bool = False
    set_counterparty_account_id: Optional[int] = None
    set_exclude_from_audit: bool = False
    apply_to_pending: bool = False


def _validate(body: RuleIn):
    if body.set_kind not in KINDS:
        raise HTTPException(422, "kind inválido")
    if body.field not in ("description_raw", "counterparty", "merchant_normalized"):
        raise HTTPException(422, "field inválido")
    if body.amount_sign not in ("any", "positive", "negative"):
        raise HTTPException(422, "amount_sign inválido")
    try:
        re.compile(body.pattern)
    except re.error as e:
        raise HTTPException(422, f"regex inválida: {e}")


def _out(r: ExpRule) -> dict:
    return {c: getattr(r, c) for c in (
        "id", "priority", "account_id", "field", "pattern", "amount_sign", "set_kind",
        "set_category_id", "set_entity_id", "set_merchant", "set_needs_review", "set_counterparty_account_id",
        "set_exclude_from_audit", "active", "origin")}


@router.get("")
def list_rules(db: Session = Depends(get_exp_db)):
    return [_out(r) for r in db.query(ExpRule).order_by(ExpRule.priority, ExpRule.id)]


class PreviewIn(RuleIn):
    replaces: list[int] = []


@router.post("/preview")
def preview_rule(body: PreviewIn, db: Session = Depends(get_exp_db)):
    """Impacto de una regla sobre las filas pendientes y conflictos con otras reglas, sin guardar nada."""
    _validate(body)
    r = ExpRule(**body.model_dump(exclude={"apply_to_pending", "replaces"}), origin="manual")
    hits = rules_svc.pending_matches(db, r)
    return {"count": len(hits), "sample": [{"id": t.id, "description": t.description_raw} for t in hits[:20]],
            "conflicts": rule_suggest.check_conflicts(db, r, replaces=body.replaces)}


class SuggestIn(BaseModel):
    tx_id: int
    kind: Optional[str] = None
    category_id: Optional[int] = None
    entity_id: Optional[int] = None


@router.post("/suggest")
def suggest_rules(body: SuggestIn, db: Session = Depends(get_exp_db)):
    """Al clasificar un movimiento: reglas existentes que conviene ampliar en vez de crear una nueva."""
    t = db.get(ExpTransaction, body.tx_id)
    if t is None:
        raise HTTPException(404, "Movimiento inexistente")
    key = match_key(t.merchant_normalized or t.description_raw)
    if not key:
        raise HTTPException(422, "No hay comercio para crear la regla")
    kind = body.kind or t.kind
    category_id = body.category_id if body.category_id is not None else t.category_id
    sign = "positive" if t.amount > 0 else "negative"
    found = rule_suggest.find_candidates(
        db.query(ExpRule).all(), key=key, field="merchant_normalized", amount_sign=sign, kind=kind, category_id=category_id,
        account_id=t.account_id, entity_id=body.entity_id if body.entity_id is not None else t.entity_id)
    candidates = []
    for r in found:
        proposed = rule_suggest.extend_pattern(r.pattern, key)
        probe = ExpRule(**{c: getattr(r, c) for c in (
            "id", "priority", "account_id", "field", "amount_sign", "set_kind", "set_category_id", "set_entity_id")},
            pattern=proposed, origin="manual")
        candidates.append({"rule": _out(r), "proposed_pattern": proposed,
                           "conflicts": rule_suggest.check_conflicts(db, probe, replaces=[r.id])})
    new_rule = ExpRule(pattern=re.escape(key), field="merchant_normalized", amount_sign=sign, set_kind=kind,
                       set_category_id=category_id, set_entity_id=body.entity_id, priority=100, origin="manual")
    return {"key": key, "candidates": candidates, "new_rule_conflicts": rule_suggest.check_conflicts(db, new_rule)}


_SIG_COLS = ("account_id", "field", "amount_sign", "set_kind", "set_category_id", "set_entity_id", "set_merchant",
             "set_needs_review", "set_counterparty_account_id", "set_exclude_from_audit")


def _merged_rule(members: list[ExpRule], pattern: str) -> ExpRule:
    """Regla (sin persistir) con la firma común del grupo y la prioridad mínima."""
    first = members[0]
    return ExpRule(**{c: getattr(first, c) for c in _SIG_COLS}, pattern=pattern,
                   priority=min(m.priority for m in members), origin="manual")


@router.get("/similar-groups")
def similar_groups(db: Session = Depends(get_exp_db)):
    """Grupos de reglas redundantes y el patrón único que las reemplazaría (nada se guarda)."""
    out = []
    for members in rule_suggest.group_rules(db.query(ExpRule).order_by(ExpRule.priority, ExpRule.id).all()):
        pattern = rule_suggest.unified_pattern(members)
        merged = _merged_rule(members, pattern)
        hits = rules_svc.pending_matches(db, merged)
        out.append({
            "rule_ids": [m.id for m in members], "rules": [_out(m) for m in members], "proposed_pattern": pattern,
            "priority": merged.priority,
            "matched": {"count": len(hits), "sample": [{"id": t.id, "description": t.description_raw} for t in hits[:20]]},
            "conflicts": rule_suggest.check_conflicts(db, merged, replaces=[m.id for m in members]),
        })
    return out


class UnifyIn(BaseModel):
    rule_ids: list[int]
    pattern: str


@router.post("/unify")
def unify_rules(body: UnifyIn, db: Session = Depends(get_exp_db)):
    """Reemplaza un grupo de reglas por una sola (misma firma, prioridad mínima). Todo o nada."""
    ids = list(dict.fromkeys(body.rule_ids))
    if not body.pattern.strip():
        raise HTTPException(422, "El patrón no puede estar vacío")
    if len(ids) < 2:
        raise HTTPException(422, "Se necesitan al menos 2 reglas")
    members = [db.get(ExpRule, i) for i in ids]
    if any(m is None for m in members):
        raise HTTPException(404, "Alguna regla ya no existe")
    if any(m.origin == "seed" for m in members):
        raise HTTPException(409, "Las reglas semilla no se unifican")
    if len({rule_suggest.signature(m) for m in members}) != 1:
        raise HTTPException(422, "Las reglas no tienen la misma configuración")
    try:
        re.compile(body.pattern)
    except re.error as e:
        raise HTTPException(422, f"regex inválida: {e}")
    new = _merged_rule(members, body.pattern)
    try:
        db.add(new); db.flush()
        for t in db.query(ExpTransaction).filter(ExpTransaction.rule_id.in_(ids)):
            t.rule_id = new.id if rules_svc.matches_pending(new, t) else None
        repointed = db.query(ExpTransaction).filter(ExpTransaction.rule_id == new.id).count()
        for m in members:
            db.delete(m)
        db.commit()
    except Exception:
        db.rollback()
        raise
    applied = rules_svc.apply_rule_to_pending(db, new)
    return {"rule": _out(new), "deleted": ids, "repointed": repointed, "applied": applied}


@router.post("", status_code=201)
def create_rule(body: RuleIn, db: Session = Depends(get_exp_db)):
    _validate(body)
    r = ExpRule(**body.model_dump(exclude={"apply_to_pending"}), origin="manual")
    db.add(r); db.commit()
    applied = rules_svc.apply_rule_to_pending(db, r) if body.apply_to_pending else 0
    return {**_out(r), "applied": applied}


@router.post("/reapply")
def reapply_rules(include_rule_rows: bool = False, db: Session = Depends(get_exp_db)):
    """Pasa las filas pendientes por las reglas vigentes (útil después de editar o recargar reglas).
    include_rule_rows=true re-evalúa también las ya clasificadas por una regla (nunca las manuales)."""
    return rules_svc.reclassify_pending(db, include_rule_rows)


class RulePatch(BaseModel):
    pattern: Optional[str] = None
    set_kind: Optional[str] = None
    priority: Optional[int] = None
    field: Optional[str] = None
    amount_sign: Optional[str] = None
    account_id: Optional[int] = None
    set_category_id: Optional[int] = None
    set_entity_id: Optional[int] = None
    set_merchant: Optional[str] = None
    set_needs_review: Optional[bool] = None
    set_counterparty_account_id: Optional[int] = None
    set_exclude_from_audit: Optional[bool] = None
    active: Optional[bool] = None
    apply_to_pending: bool = False


@router.patch("/{rule_id}")
def patch_rule(rule_id: int, body: RulePatch, db: Session = Depends(get_exp_db)):
    """Edita una regla. Si era 'seed' pasa a 'manual': así recargar las semillas no pisa tus cambios."""
    r = db.get(ExpRule, rule_id)
    if r is None:
        raise HTTPException(404, "Regla inexistente")
    data = body.model_dump(exclude_unset=True, exclude={"apply_to_pending"})
    probe = RuleIn(**{**{c: getattr(r, c) for c in ("pattern", "set_kind", "field", "amount_sign")}, **{
        k: v for k, v in data.items() if k in ("pattern", "set_kind", "field", "amount_sign") and v is not None}})
    _validate(probe)
    for k, v in data.items():
        setattr(r, k, v)
    r.origin = "manual"
    db.commit()
    applied = rules_svc.apply_rule_to_pending(db, r) if body.apply_to_pending and r.active else 0
    return {**_out(r), "applied": applied}


@router.delete("/{rule_id}")
def delete_rule(rule_id: int, db: Session = Depends(get_exp_db)):
    r = db.get(ExpRule, rule_id)
    if r is None:
        raise HTTPException(404, "Regla inexistente")
    if r.origin == "seed":
        raise HTTPException(409, "Las reglas semilla no se borran (se volverían a cargar): desactivala")
    db.query(ExpTransaction).filter(ExpTransaction.rule_id == rule_id).update({"rule_id": None})
    db.delete(r); db.commit()
    return {"deleted": rule_id}


class Reorder(BaseModel):
    ids: list[int]


@router.post("/reorder")
def reorder_rules(body: Reorder, db: Session = Depends(get_exp_db)):
    """Define el orden de evaluación (el primero gana). `ids` debe contener TODAS las reglas. Sólo cambian de
    prioridad las que cambian de lugar; las semilla que se mueven pasan a 'manual'."""
    rules = db.query(ExpRule).order_by(ExpRule.priority, ExpRule.id).all()
    if sorted(body.ids) != sorted(r.id for r in rules):
        raise HTTPException(422, "ids debe contener todas las reglas, sin repetir")
    prios = sorted(r.priority for r in rules)
    if len(set(prios)) != len(prios):
        prios = [(i + 1) * 10 for i in range(len(rules))]
    by_id = {r.id: r for r in rules}
    moved = 0
    for pos, rid in enumerate(body.ids):
        r = by_id[rid]
        if r.priority != prios[pos]:
            r.priority = prios[pos]
            r.origin = "manual"
            moved += 1
    db.commit()
    return {"moved": moved}
