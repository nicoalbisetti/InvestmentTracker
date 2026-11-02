"""Sugerencias para reutilizar/unificar reglas de clasificación (sin tocar el motor de matching)."""
import re
from typing import Optional, Sequence

from sqlalchemy.orm import Session

from app.expenses.models import ExpRule, ExpTransaction
from app.expenses.services.rules import matches_pending

MIN_FRAGMENT = 8    # fragmento común mínimo para considerar dos textos "parecidos"
MIN_COMMON = 12     # fragmento común mínimo para unificar con un solo fragmento (si no, alternativas)


# Texto genérico que agrega el banco: no identifica al comercio, así que no cuenta como "parecido".
NOISE = ("COMPRACONTARJETADEDEBITO", "COMPRACONTARJETADECREDITO", "PAGODESERVICIOS", "PAGODESERVICIO", "TARJNRO", "WWW")
_NOISE_RE = re.compile("|".join(NOISE))


def signal(core: str) -> str:
    """Parte de un texto que identifica al comercio (sin el ruido genérico del banco)."""
    return _NOISE_RE.sub("", core)


def literal_cores(pattern: str) -> Optional[list[str]]:
    """Ramas literales de un patrón `^A$|^B$` (sin anclas, en mayúsculas), o None si no es puramente literal."""
    cores = []
    for branch in pattern.split("|"):
        branch = branch.removeprefix("^").removesuffix("$")
        if not branch or not branch.isalnum():
            return None
        cores.append(branch.upper())
    return cores


def literal_core(pattern: str) -> Optional[str]:
    """Texto literal de un patrón de una sola rama; None si es regex no literal o tiene varias ramas."""
    cores = literal_cores(pattern)
    return cores[0] if cores and len(cores) == 1 else None


def longest_common_substring(a: str, b: str) -> str:
    best_len = best_end = 0
    prev = [0] * (len(b) + 1)
    for i in range(1, len(a) + 1):
        cur = [0] * (len(b) + 1)
        for j in range(1, len(b) + 1):
            if a[i - 1] == b[j - 1]:
                cur[j] = prev[j - 1] + 1
                if cur[j] > best_len:
                    best_len, best_end = cur[j], i
        prev = cur
    return a[best_end - best_len:best_end]


def _best_fragment(cores_a: list[str], cores_b: list[str]) -> str:
    return max((longest_common_substring(signal(a), signal(b)) for a in cores_a for b in cores_b), key=len, default="")


def signature(rule: ExpRule) -> tuple:
    return (rule.account_id, rule.field, rule.amount_sign, rule.set_kind, rule.set_category_id, rule.set_entity_id,
            rule.set_merchant, rule.set_needs_review, rule.set_counterparty_account_id, rule.set_exclude_from_audit)


def extend_pattern(pattern: str, key: str) -> str:
    """Agrega una rama que matchea `key`; si el patrón ya la matchea, lo devuelve igual."""
    if re.search(pattern, key, re.I):
        return pattern
    return f"{pattern}|^{re.escape(key)}$"


def unified_pattern(rules: list[ExpRule]) -> str:
    """Un fragmento común largo si lo hay; si no, alternativas con los patrones originales (nunca matchea menos)."""
    ordered = sorted(rules, key=lambda r: r.id or 0)
    cores = [signal(c) for r in ordered for c in (literal_cores(r.pattern) or [])]
    if cores and len(cores) >= len(ordered):
        shortest = min(cores, key=len)
        common = ""
        for size in range(len(shortest), 0, -1):
            found = next((shortest[i:i + size] for i in range(len(shortest) - size + 1)
                          if all(shortest[i:i + size] in c for c in cores)), None)
            if found:
                common = found
                break
        raw = [c for r in ordered for c in (literal_cores(r.pattern) or [])]
        if len(common) >= MIN_COMMON and all(common in c for c in raw):
            return re.escape(common)
    seen: list[str] = []
    for r in ordered:
        if r.pattern not in seen:
            seen.append(r.pattern)
    return "|".join(seen)


def compatible(rule: ExpRule, *, account_id: Optional[int], entity_id: Optional[int]) -> bool:
    """La regla se puede ampliar para este movimiento sin cambiar a qué cuenta aplica ni qué entidad asigna."""
    return rule.account_id in (None, account_id) and rule.set_entity_id == entity_id


def find_candidates(rules: list[ExpRule], *, key: str, field: str, amount_sign: str, kind: str,
                    category_id: Optional[int], account_id: Optional[int] = None,
                    entity_id: Optional[int] = None) -> list[ExpRule]:
    scored = []
    for r in rules:
        if not r.active or r.origin == "seed":
            continue
        if (r.field, r.amount_sign, r.set_kind, r.set_category_id) != (field, amount_sign, kind, category_id):
            continue
        if not compatible(r, account_id=account_id, entity_id=entity_id):
            continue
        cores = literal_cores(r.pattern)
        if cores is None:
            continue
        frag = _best_fragment(cores, [key.upper()])
        if len(frag) >= MIN_FRAGMENT:
            scored.append((len(frag), r))
    return [r for _, r in sorted(scored, key=lambda x: -x[0])]


def group_rules(rules: list[ExpRule]) -> list[list[ExpRule]]:
    """Grupos (≥2) de reglas activas, no seed y literales, con la misma firma y textos parecidos."""
    by_sig: dict[tuple, list[ExpRule]] = {}
    for r in rules:
        if r.active and r.origin != "seed" and literal_cores(r.pattern) is not None:
            by_sig.setdefault(signature(r), []).append(r)
    out = []
    for members in by_sig.values():
        parent = list(range(len(members)))

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        cores = [literal_cores(m.pattern) for m in members]
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                if len(_best_fragment(cores[i], cores[j])) >= MIN_FRAGMENT:
                    parent[find(i)] = find(j)
        comps: dict[int, list[ExpRule]] = {}
        for i, m in enumerate(members):
            comps.setdefault(find(i), []).append(m)
        out += [sorted(c, key=lambda r: r.id or 0) for c in comps.values() if len(c) >= 2]
    return out


def _sample(txs: list[ExpTransaction]) -> list[dict]:
    return [{"id": t.id, "description": t.description_raw} for t in txs[:5]]


def check_conflicts(db: Session, probe: ExpRule, *, replaces: Sequence[int] = ()) -> dict:
    """Qué cambiaría `probe` (sin guardar) sobre TODOS los movimientos. Solo informa: nunca bloquea."""
    target = (probe.set_kind, probe.set_category_id)
    manual: list[ExpTransaction] = []
    by_rule: dict[int, list[ExpTransaction]] = {}
    lost: list[ExpTransaction] = []
    for t in db.query(ExpTransaction):
        hit = matches_pending(probe, t)
        if not hit:
            if t.rule_id in replaces:
                lost.append(t)
            continue
        current = (t.kind, t.category_id if probe.set_category_id is not None else None)
        wanted = (target[0], target[1] if probe.set_category_id is not None else None)
        if current == wanted:
            continue
        if t.classification_source == "manual":
            manual.append(t)
        elif t.classification_source == "rule" and t.rule_id is not None and t.rule_id not in replaces:
            by_rule.setdefault(t.rule_id, []).append(t)
    rules = {r.id: r for r in db.query(ExpRule).filter(ExpRule.id.in_(by_rule))} if by_rule else {}
    mine = (probe.priority, probe.id or float("inf"))
    return {
        "manual": {"count": len(manual), "sample": _sample(manual)},
        "other_rules": [{"rule_id": rid, "count": len(txs), "sample": _sample(txs)} for rid, txs in by_rule.items()],
        "shadowed_by": [rid for rid in by_rule if rid in rules and (rules[rid].priority, rid) < mine],
        "lost": {"count": len(lost), "sample": _sample(lost)},
    }
