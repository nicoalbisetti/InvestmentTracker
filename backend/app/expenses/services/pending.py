"""Extractos pendientes de importar: un extracto mensual por cuenta, desde su fecha de alta (`opened_on`)."""
from datetime import date, timedelta

from sqlalchemy.orm import Session

from app.expenses.models import ExpAccount, ExpEmptyPeriod, ExpImportBatch

# Los extractos de cuenta no empiezan/terminan justo el 1 ni el último día (fines de semana, cierres): se tolera este desvío
TOLERANCE_DAYS = 5


def _ym(d: date) -> str:
    return f"{d.year}-{d.month:02d}"


def _next_month(d: date) -> date:
    return date(d.year + (d.month == 12), d.month % 12 + 1, 1)


def _months(start: date, end: date) -> list[date]:
    out, m = [], date(start.year, start.month, 1)
    while m <= end:
        out.append(m)
        m = _next_month(m)
    return out


def _covered_by_ranges(ranges: list[tuple[date, date]], month: date) -> bool:
    """El mes cuenta como cubierto si la unión de los períodos importados lo abarca (con tolerancia en los bordes)."""
    tol = timedelta(days=TOLERANCE_DAYS)
    last = _next_month(month) - timedelta(days=1)
    merged: list[list[date]] = []
    for s, e in sorted(ranges):
        if merged and s <= merged[-1][1] + tol:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return any(s <= month + tol and e >= last - tol for s, e in merged)


def pending_statements(db: Session, today: date) -> dict:
    """Por cuenta con extractos: meses cerrados sin importar (desde `opened_on`) y el mes en curso como "abierto"."""
    current = date(today.year, today.month, 1)
    accounts = db.query(ExpAccount).filter(ExpAccount.active.is_(True), ExpAccount.has_statements.is_(True)).order_by(ExpAccount.id)
    out = []
    for a in accounts:
        batches = db.query(ExpImportBatch).filter_by(account_id=a.id, status="confirmed").all()
        if a.kind == "credit_card":  # la fatura se imputa al mes de su vencimiento (`statement_period`)
            done = {b.statement_period for b in batches if b.statement_period}
            covered = lambda m: _ym(m) in done  # noqa: E731
            first_imported = min((date(int(p[:4]), int(p[5:7]), 1) for p in done), default=None)
        else:
            ranges = [(b.period_start, b.period_end) for b in batches if b.period_start and b.period_end]
            covered = lambda m: _covered_by_ranges(ranges, m)  # noqa: E731
            first_imported = min((r[0].replace(day=1) for r in ranges), default=None)
        start = a.opened_on.replace(day=1) if a.opened_on else first_imported
        if start is None:  # sin fecha de alta ni extractos: no hay desde cuándo exigirlos
            continue
        empty = {e.period for e in db.query(ExpEmptyPeriod).filter_by(account_id=a.id)}
        closed = [m for m in _months(start, current) if m < current]
        missing = [_ym(m) for m in closed if not covered(m) and _ym(m) not in empty]
        last = max((b.period_end for b in batches if b.period_end), default=None)
        out.append({
            "account_id": a.id, "name": a.name, "kind": a.kind, "opened_on": a.opened_on.isoformat() if a.opened_on else None,
            "missing": missing, "current_month": _ym(current), "current_month_imported": covered(current) if start <= current else True,
            "last_period_end": last.isoformat() if last else None, "empty_months": sorted(empty),
        })
    return {"accounts": out, "pending_accounts": sum(1 for x in out if x["missing"]),
            "pending_statements": sum(len(x["missing"]) for x in out)}


def _check_period(period: str) -> str:
    try:
        y, m = int(period[:4]), int(period[5:7])
        if len(period) != 7 or period[4] != "-" or not 1 <= m <= 12:
            raise ValueError
    except ValueError:
        raise ValueError("El período tiene que ser YYYY-MM")
    return f"{y}-{m:02d}"


def mark_empty(db: Session, account_id: int, periods: list[str]) -> list[str]:
    """Marca meses como "sin movimientos" (idempotente). Devuelve los meses marcados de la cuenta."""
    periods = [_check_period(p) for p in periods]
    have = {e.period for e in db.query(ExpEmptyPeriod).filter_by(account_id=account_id)}
    for p in sorted(set(periods) - have):
        db.add(ExpEmptyPeriod(account_id=account_id, period=p))
    db.commit()
    return sorted(have | set(periods))


def unmark_empty(db: Session, account_id: int, period: str) -> None:
    db.query(ExpEmptyPeriod).filter_by(account_id=account_id, period=_check_period(period)).delete()
    db.commit()
