"""Resumen de tarjeta Santander Argentina, formato nuevo (desde ago-2026): "Resumen Visa" / "Resumen American Express",
texto corrido en tabla.

Una línea de texto = un movimiento: `[dd/mm/aa] descripción [n de N] comprobante  $ importe | U$S importe`.
La fecha se arrastra a las líneas siguientes (y entre páginas). Mismo criterio de signos e imputación que el layout
anterior: consumo negativo, crédito positivo; consumos e impuestos se imputan al vencimiento y conservan su fecha
original en `purchase_date`; los pagos llevan su fecha real.
"""
import re
from datetime import date
from decimal import Decimal
from typing import Optional

from app.expenses.parsers.base import Check, ParsedRow, ParsedStatement, ParseError
from app.expenses.parsers.numbers import parse_money
from app.expenses.parsers.santander_ar_account_pdf import mask

TOL_ARS, TOL_USD = Decimal("1.00"), Decimal("0.011")
DATE = r"\d{2}/\d{2}/\d{2}"
DATES_ROW = re.compile(rf"^({DATE})\s+({DATE})\s+({DATE})\s+({DATE})\s+({DATE})\s+({DATE})$")
ARS = r"-?\$\s*-?[\d.]+,\d{2}"
USD = r"-?U\$S\s*-?[\d.]+,\d{2}"
LEAD_DATE = re.compile(rf"^({DATE})\s+(.*)$")
PREV_BALANCE = re.compile(rf"^(?:{DATE}\s+)?Saldo anterior\s+({ARS})(?:\s+({USD}))?$")
PAYMENT = re.compile(rf"^Su pago en pesos\s+(?:([\d.]*\d,\d{{2}})\s+tc[\d.,]+\s+)?({ARS})(?:\s+({USD}))?$")
CREDIT = re.compile(rf"^(?!Saldo)(.*?)\s+(-\$\s*[\d.]+,\d{{2}})(?:\s+({USD}))?$")   # crédito suelto (p. ej. bonificación)
DEBT_TRANSFER = re.compile(rf"^Transferencia deuda\b.*?\s({ARS})\s+({USD})$")
CUOTA = re.compile(r"\s(\d{1,2}) de (\d{1,2})\s")
MOVEMENT = re.compile(rf"^(.*?)\s+(\d{{6}})\s+(?:({ARS})|({USD}))$")
TAX = re.compile(rf"^(.*?)\s+({ARS})(?:\s+({USD}))?$")
SUBTOTAL = re.compile(rf"^Subtotal de .*?\s({ARS})(?:\s+({USD}))?$")
TOTAL = re.compile(rf"^Total a pagar\s+({ARS})(?:\s+({USD}))?$")
SKIP = re.compile(r"^(Fecha\s+Descripci|Copia fiel|Visa cr[eé]dito|Movimientos de |Tarjetas incluidas|Terminada en|de [A-ZÁ-Ú]|Impuestos, intereses)", re.I)


def _d(tok: str) -> date:
    dd, mm, yy = tok.split("/")
    return date(2000 + int(yy), int(mm), int(dd))


def _money(tok: Optional[str]) -> Decimal:
    """'-$ 1.234.567,89' -> -1234567.89 (signo de resumen: cargo +, crédito −); None -> 0."""
    return parse_money(tok) if tok else Decimal("0")


def is_new_layout(text: str) -> bool:
    return bool(re.search(r"^Resumen (Visa|American Express)\b", text, re.M)) and "Período de consumos" in text and bool(
        re.search(r"Copia fiel de carácter informativo", text))


def parse_text(pages: list[str]) -> ParsedStatement:
    lines = [ln.strip() for p in pages for ln in p.splitlines() if ln.strip()]
    dates = next((m for m in (DATES_ROW.match(ln) for ln in lines) if m), None)
    if not dates:
        raise ParseError("No se encontró cierre/vencimiento")
    close, due = _d(dates.group(3)), _d(dates.group(4))

    section = None   # prev | moves | taxes
    cur_date: Optional[date] = None
    items: list[dict] = []
    prev = {"ARS": Decimal("0"), "USD": Decimal("0")}
    subtotals = {"ARS": Decimal("0"), "USD": Decimal("0")}
    total = None
    for ln in lines:
        if ln.startswith("Pago anterior y devoluciones"):
            section = "prev"; continue
        if ln.startswith("Movimientos de "):
            section = "moves"; continue
        if ln.startswith("Impuestos, intereses y percepciones"):
            section = "taxes"; continue
        if (m := TOTAL.match(ln)):
            total = {"ARS": _money(m.group(1)), "USD": _money(m.group(2))}; section = None; continue
        if (m := SUBTOTAL.match(ln)):
            subtotals["ARS"] += _money(m.group(1)); subtotals["USD"] += _money(m.group(2)); continue
        if section is None or SKIP.match(ln) or ln.startswith(("Saldo del resumen anterior", "Fecha ")):
            continue
        lead = LEAD_DATE.match(ln)
        if lead:
            cur_date, ln = _d(lead.group(1)), lead.group(2)
        if section == "prev":
            if (m := PREV_BALANCE.match(f"{ln}")) and ln.startswith("Saldo anterior"):
                prev = {"ARS": _money(m.group(1)), "USD": _money(m.group(2))}
            elif (m := PAYMENT.match(ln)):
                items.append({"kind": "payment", "when": cur_date, "desc": "SU PAGO EN PESOS", "cash": parse_money(m.group(1)) if m.group(1) else None,
                              "ars": _money(m.group(2)), "usd": _money(m.group(3)), "cuota": None})
            elif (m := DEBT_TRANSFER.match(ln)):
                items.append({"kind": "debt", "when": cur_date, "desc": "TRANSFERENCIA DEUDA", "cash": None,
                              "ars": _money(m.group(1)), "usd": _money(m.group(2)), "cuota": None})
            elif (m := CREDIT.match(ln)):
                items.append({"kind": "credit", "when": cur_date, "desc": m.group(1), "cash": None,
                              "ars": _money(m.group(2)), "usd": _money(m.group(3)), "cuota": None})
            continue
        if cur_date is None:
            continue
        if section == "moves":
            m = MOVEMENT.match(ln)
            if not m:
                continue  # continuación de la descripción (nº de comprobante largo, referencia)
            desc = m.group(1)
            cuota = None
            if (c := CUOTA.search(f" {desc} ")):
                cuota = (int(c.group(1)), int(c.group(2)))
                desc = re.sub(r"\s\d{1,2} de \d{1,2}$", "", desc)
            items.append({"kind": "move", "when": cur_date, "desc": desc, "cash": None, "cuota": cuota,
                          "ars": _money(m.group(3)), "usd": _money(m.group(4))})
        else:  # impuestos: la descripción lleva importes intermedios ("2,00%( 4459,98) $ 89,19"); vale el último
            m = TAX.match(re.sub(rf"\$\s+(?=\$)", "", ln))
            if m:
                items.append({"kind": "tax", "when": cur_date, "desc": re.sub(r"\s\$\s(?=\d)", " ", m.group(1)).rstrip(" $"), "cash": None, "cuota": None,
                              "ars": _money(m.group(2)), "usd": _money(m.group(3)), "tax": True})
    if not items:
        raise ParseError("No se encontraron movimientos")

    rows: list[ParsedRow] = []
    printed = {"ARS": Decimal("0"), "USD": Decimal("0")}
    consumption = {"ARS": Decimal("0"), "USD": Decimal("0")}
    for it in items:
        desc = mask(it["desc"]).strip()
        for cur, key in (("ARS", "ars"), ("USD", "usd")):
            printed[cur] += it[key]
            if it["kind"] == "move":
                consumption[cur] += it[key]
        if it["kind"] == "payment" and it["cash"] is not None:
            targets = [("ARS", it["cash"])]          # pesos efectivamente debitados (incluye USD x TC)
        else:
            targets = [(c, -it[k]) for c, k in (("ARS", "ars"), ("USD", "usd")) if it[k] != 0]
        for cur, amount in targets:
            if it["kind"] == "payment":
                row_date, purchase, hint = it["when"], None, "card_payment"
            elif it["kind"] == "debt":
                row_date, purchase, hint = due, it["when"], "fx_conversion"
            else:
                row_date, purchase, hint = due, it["when"], ("refund" if amount > 0 else None)
            n, tot = it["cuota"] if it["cuota"] and it["cuota"][1] > 1 else (None, None)
            rows.append(ParsedRow(date=row_date, purchase_date=purchase, description_raw=desc, amount=amount, currency=cur,
                                  installment_number=n, installment_total=tot, kind_hint=hint))

    checks = [Check("rows_found", bool(rows), f"{len(rows)} filas"), Check("total_found", total is not None, "línea 'Total a pagar' presente")]
    if total is not None:
        exp = {c: prev[c] + printed[c] for c in prev}
        checks += [
            Check("total_ars", abs(exp["ARS"] - total["ARS"]) <= TOL_ARS, f"saldo anterior + movimientos = Total a pagar (dif {exp['ARS'] - total['ARS']:.2f})"),
            Check("total_usd", abs(exp["USD"] - total["USD"]) <= TOL_USD, f"dif USD {exp['USD'] - total['USD']:.2f}"),
        ]
    checks += [Check("subtotal_ars", abs(consumption["ARS"] - subtotals["ARS"]) <= TOL_ARS, "Σ consumos = 'Subtotal'"),
               Check("subtotal_usd", abs(consumption["USD"] - subtotals["USD"]) <= TOL_USD, "Σ consumos USD = 'Subtotal'")]
    return ParsedStatement(
        parser_key="santander_ar_card_pdf", rows=rows, currencies=sorted({r.currency for r in rows}) or ["ARS"],
        period_start=min((r.purchase_date for r in rows if r.purchase_date), default=None), period_end=due,
        statement_due_date=due, statement_period=due.strftime("%Y-%m"),
        declared_totals={"ARS": total["ARS"] if total else None, "USD": total["USD"] if total else None, "close_date": close.isoformat()},
        validation=checks, account_hint="AMEX" if re.search(r"^Resumen American Express", pages[0], re.M) else "VISA",
    )
