"""Fatura de la tarjeta Inter (Brasil, PDF protegido con clave).

La clave se toma de `pdf_password` (opción de parse) o de la variable de entorno INTER_PDF_PASSWORD; no se guarda ni
se registra. El PDF trae: resumen (total y vencimiento en el encabezado de cada página, "Despesas do mês",
"Fatura atual"), y el detalle "Despesas da fatura" por tarjeta (puede haber adicionales/virtuales) con filas
`dd de mmm. aaaa DESCRIPCIÓN - [+ ]R$ importe`. Los números de tarjeta no se guardan.

Convención: consumo negativo; crédito (`+ R$`) positivo. Consumos imputados al vencimiento (conservan su fecha de compra);
el crédito "PAGTO DEBITO AUTOMATICO" es el pago de la fatura anterior y lleva su fecha real.
"""
import os
import re
from datetime import date
from decimal import Decimal
from typing import Optional

from app.expenses.parsers._pdf import first_page_text, is_pdf, open_pdf, read_bytes
from app.expenses.parsers.base import Check, ParsedRow, ParsedStatement, ParseError
from app.expenses.parsers.numbers import parse_money

PASSWORD_ENV = "INTER_PDF_PASSWORD"
MONTHS = {"jan": 1, "fev": 2, "mar": 3, "abr": 4, "mai": 5, "jun": 6, "jul": 7, "ago": 8, "set": 9, "out": 10, "nov": 11, "dez": 12}
HEADER_RE = re.compile(r"^\S+\*+\S+ (\d{2})/(\d{2})/(\d{4}) R\$ ([\d.]+,\d{2})$")
CARD_RE = re.compile(r"^CARTÃO \S+$")
CARD_TOTAL_RE = re.compile(r"^Total CARTÃO \S+ R\$ ([\d.]+,\d{2})$")
ROW_RE = re.compile(r"^(\d{2}) de ([a-zç]{3})\.? (\d{4}) (.+?) (\+ )?R\$ ([\d.]+,\d{2})$", re.I)
SUMMARY_KEYS = {
    "expenses": "Despesas do mês", "interest": "Valor total de juros e encargos",
    "prepaid": "Valor antecipado", "current": "Fatura atual",
}
TOL = Decimal("0.01")


def parse_pages(pages: list[str]) -> dict:
    """Interpreta el texto de las páginas (sin tocar el PDF: sirve también para volcados de texto)."""
    out = {"due": None, "header_total": None, "summary": {}, "sections": [], "rows": []}
    current = None
    in_detail = False
    for text in pages:
        for line in (l.strip() for l in text.splitlines()):
            m = HEADER_RE.match(line)
            if m and out["due"] is None:
                out["due"] = date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
                out["header_total"] = parse_money(m.group(4))
            for key, label in SUMMARY_KEYS.items():
                mm = re.match(rf"^{re.escape(label)} R\$ ([\d.]+,\d{{2}})$", line)
                if mm and key not in out["summary"]:
                    out["summary"][key] = parse_money(mm.group(1))
            if line == "Despesas da fatura":
                in_detail = True
                continue
            if not in_detail:
                continue
            if CARD_RE.match(line):
                current = {"rows": [], "total": None}
                out["sections"].append(current)
                continue
            mt = CARD_TOTAL_RE.match(line)
            if mt and current is not None:
                current["total"] = parse_money(mt.group(1))
                continue
            mr = ROW_RE.match(line)
            if mr and current is not None and MONTHS.get(mr.group(2).lower()):
                desc = re.sub(r"\s+-$", "", mr.group(4)).strip()
                row = {"date": date(int(mr.group(3)), MONTHS[mr.group(2).lower()], int(mr.group(1))), "desc": desc,
                       "credit": bool(mr.group(5)), "amount": parse_money(mr.group(6))}
                current["rows"].append(row)
                out["rows"].append(row)
    return out


class InterCardPdf:
    key = "inter_card_pdf"

    def detect(self, filename: str, head_bytes: bytes) -> bool:
        if not is_pdf(head_bytes):
            return False
        t = first_page_text(head_bytes, os.environ.get(PASSWORD_ENV))
        return "Resumo da fatura" in t and "Data de Vencimento" in t

    def parse(self, path, pdf_password: Optional[str] = None, **_) -> ParsedStatement:
        data = read_bytes(path)
        pwd = pdf_password or os.environ.get(PASSWORD_ENV)
        try:
            with open_pdf(data, pwd) as pdf:
                pages = [p.extract_text() or "" for p in pdf.pages]
        except Exception as e:  # noqa: BLE001  (no se incluye el mensaje original: podría ser sensible)
            raise ParseError(f"No se pudo abrir el PDF ({type(e).__name__}): ¿falta o es incorrecta la clave?") from None
        parsed = parse_pages(pages)
        return self.build(parsed)

    def build(self, parsed: dict) -> ParsedStatement:
        due = parsed["due"]
        if due is None:
            raise ParseError("No se encontró el vencimiento de la fatura")
        rows: list[ParsedRow] = []
        for r in parsed["rows"]:
            if r["credit"]:
                is_payment = r["desc"].upper().startswith(("PAGTO", "PAGAMENTO"))
                rows.append(ParsedRow(date=r["date"], description_raw=r["desc"], amount=r["amount"], currency="BRL",
                                      kind_hint="card_payment" if is_payment else "refund"))
            else:
                rows.append(ParsedRow(date=due, purchase_date=r["date"], description_raw=r["desc"], amount=-r["amount"], currency="BRL"))

        s = parsed["summary"]
        spent = sum((r["amount"] for r in parsed["rows"] if not r["credit"]), Decimal("0"))
        checks = [
            Check("summary_found", {"expenses", "current"} <= set(s) and parsed["header_total"] is not None,
                  "resumen de la fatura presente"),
            Check("rows_found", bool(rows) or s.get("expenses") == 0, f"{len(rows)} filas"),
        ]
        if {"expenses", "current"} <= set(s):
            interest, prepaid = s.get("interest", Decimal("0")), s.get("prepaid", Decimal("0"))
            checks += [
                Check("sum_expenses", abs(spent - s["expenses"]) <= TOL, "Σ consumos = 'Despesas do mês'"),
                Check("total_consistent", abs(s["expenses"] + interest - prepaid - s["current"]) <= TOL
                      and parsed["header_total"] == s["current"], "despesas + juros − antecipado = 'Fatura atual' = total del encabezado"),
            ]
        bad = [i for i, sec in enumerate(parsed["sections"], 1) if sec["total"] is not None and abs(
            sum((r["amount"] for r in sec["rows"] if not r["credit"]), Decimal("0")) - sec["total"]) > TOL]
        checks.append(Check("card_totals", not bad, f"{len(bad)} tarjeta(s) con 'Total CARTÃO' que no cierra"))

        return ParsedStatement(
            parser_key=self.key, rows=rows, currencies=["BRL"],
            period_start=min((r.purchase_date for r in rows if r.purchase_date), default=None), period_end=due,
            statement_due_date=due, statement_period=due.strftime("%Y-%m"),
            declared_totals={"statement_total": s.get("current", parsed["header_total"]), "expenses": s.get("expenses"),
                             "interest": s.get("interest")},
            validation=checks, account_hint="INTER",
        )
