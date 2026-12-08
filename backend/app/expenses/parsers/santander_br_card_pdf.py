"""Fatura de la tarjeta Santander Brasil (American Express "The Platinum Card", PDF sin clave).

Página 1: encabezado con "Total a Pagar / Vencimiento", "pagamentos realizados até dd/mm" (fecha de cierre) y el
"Resumo da Fatura" (saldo anterior, despesas Brasil/Exterior, pagos/créditos, saldo). Página 2: "Detalhamento Da Fatura"
con una sección por tarjeta (titular y adicionales): `Data Descrição Parcela R$ US$` → `dd/mm DESCRIPCIÓN [pp/tt] [- ]R$ [US$]`
y `VALOR TOTAL`. El PDF no trae el año de cada línea: se infiere como la fecha más reciente que no supera el cierre.
Los números de tarjeta no se guardan.

Convención (igual que Inter): consumo negativo imputado al vencimiento (conserva su fecha de compra); las líneas con
`-` son créditos: `PAGBOLETOBANCARIO` es el pago de la fatura anterior (card_payment, con su fecha real) y el resto, devoluciones.
"""
import re
from datetime import date
from decimal import Decimal

from app.expenses.parsers._pdf import first_page_text, is_pdf, open_pdf, read_bytes
from app.expenses.parsers.base import Check, ParsedRow, ParsedStatement, ParseError
from app.expenses.parsers.numbers import parse_money

TOL = Decimal("0.01")
MONEY = r"([\d.]+,\d{2})"
TOTAL_RE = re.compile(rf"R\$\s?{MONEY} (\d{{2}}/\d{{2}}/\d{{4}}) (\d{{2}}/\d{{2}}/\d{{4}})")
CLOSE_RE = re.compile(r"realizadosat[ée]\s?(\d{2})/(\d{2})")
SUMMARY_RES = {
    "previous": re.compile(rf"Saldo Anterior {MONEY}"),
    "brazil": re.compile(rf"Despesas/Débitos no Brasil {MONEY}"),
    "abroad": re.compile(rf"Despesas/Débitos no Exterior {MONEY}"),
    "payments": re.compile(rf"Total de Pagamentos/Créditos {MONEY}"),
    "balance": re.compile(rf"Saldo desta Fatura {MONEY}"),
}
ROW_RE = re.compile(rf"^(\d{{2}})/(\d{{2}}) (.+?) (?:(\d{{2}})/(\d{{2}}) )?(- )?{MONEY}(?: {MONEY})?$")
SECTION_TOTAL_RE = re.compile(rf"^VALOR TOTAL (-)?{MONEY}$")


def _infer_year(day: int, month: int, close: date) -> date:
    """Fecha más reciente con ese día/mes que no supera el cierre de la fatura."""
    d = date(close.year, month, day)
    return d if d <= close else date(close.year - 1, month, day)


def parse_pages(pages: list[str]) -> dict:
    """Interpreta el texto de las páginas (sin tocar el PDF: sirve también para volcados de texto)."""
    text = "\n".join(pages)
    out = {"due": None, "close": None, "header_total": None, "summary": {}, "sections": [], "rows": []}
    m = TOTAL_RE.search(text)
    if m:
        out["header_total"] = parse_money(m.group(1))
        out["due"] = date(int(m.group(2)[6:]), int(m.group(2)[3:5]), int(m.group(2)[:2]))
    if out["due"]:
        mc = CLOSE_RE.search(text)
        if mc:
            d, mo = int(mc.group(1)), int(mc.group(2))
            out["close"] = date(out["due"].year, mo, d) if date(out["due"].year, mo, d) <= out["due"] else date(out["due"].year - 1, mo, d)
    for key, rx in SUMMARY_RES.items():
        mm = rx.search(text)
        if mm:
            out["summary"][key] = parse_money(mm.group(1))

    current = None
    in_detail = False
    for line in (l.strip() for l in text.splitlines()):
        if line.startswith("Detalhamento Da Fatura"):
            in_detail = True
            continue
        if not in_detail:
            continue
        if line.startswith("Saldodepontos"):
            break
        if line == "Lançamentos e Despesas":
            current = {"rows": [], "total": None}
            out["sections"].append(current)
            continue
        if current is None:
            continue
        mt = SECTION_TOTAL_RE.match(line)
        if mt:
            current["total"] = parse_money(mt.group(2)) * (-1 if mt.group(1) else 1)
            continue
        mr = ROW_RE.match(line)
        if mr and out["close"]:
            row = {
                "day": int(mr.group(1)), "month": int(mr.group(2)), "desc": mr.group(3).strip(),
                "installment": (int(mr.group(4)), int(mr.group(5))) if mr.group(4) else None,
                "credit": bool(mr.group(6)), "amount": parse_money(mr.group(7)),
            }
            current["rows"].append(row)
            out["rows"].append(row)
    return out


class SantanderBrCardPdf:
    key = "santander_br_card_pdf"

    def detect(self, filename: str, head_bytes: bytes) -> bool:
        if not is_pdf(head_bytes):
            return False
        t = first_page_text(head_bytes)
        return "Resumo da Fatura" in t and "Total a Pagar" in t and "Banco Santander" in t and "American Express" in t

    def parse(self, path, **_) -> ParsedStatement:
        data = read_bytes(path)
        try:
            with open_pdf(data) as pdf:
                pages = [p.extract_text() or "" for p in pdf.pages]
        except Exception as e:  # noqa: BLE001
            raise ParseError(f"No se pudo abrir el PDF ({type(e).__name__})") from None
        return self.build(parse_pages(pages))

    def build(self, parsed: dict) -> ParsedStatement:
        due, close = parsed["due"], parsed["close"]
        if due is None or close is None:
            raise ParseError("No se encontró el vencimiento o el cierre de la fatura")
        rows: list[ParsedRow] = []
        for r in parsed["rows"]:
            when = _infer_year(r["day"], r["month"], close)
            num, tot = r["installment"] or (None, None)
            if r["credit"]:
                is_payment = r["desc"].upper().startswith("PAG")
                rows.append(ParsedRow(date=when, description_raw=r["desc"], amount=r["amount"], currency="BRL",
                                      kind_hint="card_payment" if is_payment else "refund"))
            else:
                rows.append(ParsedRow(date=due, purchase_date=when, description_raw=r["desc"], amount=-r["amount"],
                                      currency="BRL", installment_number=num, installment_total=tot))

        s = parsed["summary"]
        spent = sum((r["amount"] for r in parsed["rows"] if not r["credit"]), Decimal("0"))
        paid = sum((r["amount"] for r in parsed["rows"] if r["credit"]), Decimal("0"))
        checks = [
            Check("summary_found", {"previous", "brazil", "abroad", "payments", "balance"} <= set(s)
                  and parsed["header_total"] is not None, "resumen de la fatura presente"),
            Check("rows_found", bool(rows), f"{len(rows)} filas"),
        ]
        if {"previous", "brazil", "abroad", "payments", "balance"} <= set(s):
            checks += [
                Check("sum_expenses", abs(spent - (s["brazil"] + s["abroad"])) <= TOL, "Σ consumos = despesas Brasil + Exterior"),
                Check("sum_payments", abs(paid - s["payments"]) <= TOL, "Σ pagos/créditos = 'Total de Pagamentos/Créditos'"),
                Check("total_consistent", abs(s["previous"] - s["payments"] + s["brazil"] + s["abroad"] - s["balance"]) <= TOL
                      and parsed["header_total"] == s["balance"], "saldo anterior − pagos + despesas = saldo = total del encabezado"),
            ]
        bad = [i for i, sec in enumerate(parsed["sections"], 1) if sec["total"] is not None and abs(
            sum((-r["amount"] if r["credit"] else r["amount"] for r in sec["rows"]), Decimal("0")) - sec["total"]) > TOL]
        checks.append(Check("card_totals", not bad, f"{len(bad)} tarjeta(s) con 'VALOR TOTAL' que no cierra"))

        return ParsedStatement(
            parser_key=self.key, rows=rows, currencies=["BRL"],
            period_start=min((r.purchase_date or r.date for r in rows), default=None), period_end=due,
            statement_due_date=due, statement_period=due.strftime("%Y-%m"),
            declared_totals={"statement_total": s.get("balance", parsed["header_total"]), "expenses": (
                s["brazil"] + s["abroad"]) if {"brazil", "abroad"} <= set(s) else None},
            validation=checks, account_hint="AMEX",
        )
