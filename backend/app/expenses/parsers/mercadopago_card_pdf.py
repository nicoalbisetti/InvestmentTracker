"""Resumen de tarjeta de crédito Mercado Pago (Mastercard, Argentina). PDF de texto corrido.

El resumen no trae el año: sale del vencimiento que se pasa al import (`due_date`) o del nombre del archivo
(`year` = año de cierre); sin ninguno de los dos se pide la fecha (`NeedsDueDate`). Mismo criterio de signos e imputación que las
tarjetas Santander: consumos e impuestos negativos, imputados al vencimiento con la fecha original en
`purchase_date`; los pagos anticipados llevan su fecha real. Las páginas con CUIT/DNI/domicilio no se leen.
Layout visto hasta ahora: un solo resumen (sin cuotas, USD, intereses ni ajustes); esas filas siguen el mismo
formato de línea `d/mmm descripción [n/N] [operación] $ pesos [US$ dólares]` pero no están verificadas con un real.
"""
import re
from datetime import date
from decimal import Decimal
from typing import Optional

import pdfplumber

from app.expenses.parsers._pdf import first_page_text, is_pdf, read_bytes, open_pdf
from app.expenses.parsers.base import Check, NeedsDueDate, ParsedRow, ParsedStatement, ParseError
from app.expenses.parsers.numbers import parse_money
from app.expenses.parsers.santander_ar_account_pdf import mask

TOL = Decimal("0.011")
NUM = r"\d{1,3}(?:\.\d{3})*,\d{2}"
ARS_RE = re.compile(rf"(?<!S)-?\$\s?-?{NUM}")
USD_RE = re.compile(rf"-?US\$\s?-?{NUM}")
MONEY_START = re.compile(rf"(?<!S)-?\$\s?-?{NUM}|-?US\$\s?-?{NUM}")
LINE_DATE = re.compile(r"^(\d{1,2})/([a-záéíóú]{3})\s+(.*)$", re.I)
CYCLE = re.compile(r"Cierre actual\s+(\d{1,2}) de ([a-záéíóú]+)\s+Vencimiento actual\s+(\d{1,2}) de ([a-záéíóú]+)", re.I)
SECTIONS = {"Consumos": "cons", "Impuestos e intereses": "tax", "Pagos anticipados": "pay", "Ajustes y reembolsos": "adj"}
SECTION_LINE = re.compile(r"^(Consumos|Impuestos e intereses|Pagos anticipados|Ajustes y reembolsos)\d?$")
MONTHS = {"ene": 1, "feb": 2, "mar": 3, "abr": 4, "may": 5, "jun": 6, "jul": 7, "ago": 8, "sep": 9, "set": 9,
          "oct": 10, "nov": 11, "dic": 12}
SKIP = re.compile(r"^(Fecha\s+Descripci|Con tarjeta|¹|No (realizaste|tenés)|DETALLE)", re.I)


def _month(word: str) -> int:
    try:
        return MONTHS[word[:3].lower()]
    except KeyError:
        raise ParseError(f"Mes no reconocido: {word!r}")


def _amounts(text: str) -> tuple[Decimal, Decimal]:
    ars = [parse_money(m.group()) for m in ARS_RE.finditer(text)]
    usd = [parse_money(m.group()) for m in USD_RE.finditer(text)]
    return (ars[0] if ars else Decimal("0")), (usd[0] if usd else Decimal("0"))


def _year_for(month: int, ref: date) -> int:
    """Año de un día/mes que ocurre hasta la fecha de referencia (cierre)."""
    return ref.year if month <= ref.month else ref.year - 1


def parse_text(pages: list[str], year: Optional[int] = None, due_date: Optional[date] = None) -> ParsedStatement:
    text = "\n".join(pages)
    cyc = CYCLE.search(text)
    if not cyc:
        raise ParseError("No se encontró cierre/vencimiento")
    close_month, close_day = _month(cyc.group(2)), int(cyc.group(1))
    due_month = _month(cyc.group(4))
    if due_date is None:
        if year is None:
            raise NeedsDueDate("El resumen no trae el año: indicá la fecha de vencimiento")
        # `year` es el año de cierre (el nombre del archivo lleva el mes de cierre): si vence en el mes siguiente del otro año, +1
        due_date = date(year + (1 if due_month < close_month else 0), due_month, int(cyc.group(3)))
    close = date(due_date.year if close_month <= due_date.month else due_date.year - 1, close_month, close_day)

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    declared: dict[str, tuple[Decimal, Decimal]] = {}
    section: Optional[str] = None
    in_detail = False
    items, sums, subtotals = [], {}, {}
    total = None
    for ln in lines:
        if ln.startswith("DETALLE DE MOVIMIENTOS"):
            in_detail, section = True, None
            continue
        has_money = bool(MONEY_START.search(ln))
        if ln.startswith("Total a pagar") and has_money:
            total = _amounts(ln)
            if in_detail:
                section = None
            continue
        if not in_detail:
            if has_money:  # bloque Consolidado
                label = re.split(rf"\s*(?<!S)[-U]?S?\$", ln, maxsplit=1)[0].strip()
                if label.startswith("Saldo del periodo anterior"):
                    declared["prev"] = _amounts(ln)
                else:
                    for name, key in SECTIONS.items():
                        if label == name:
                            declared[key] = _amounts(ln)
            continue
        if SECTION_LINE.match(ln):
            section = SECTIONS[SECTION_LINE.match(ln).group(1)]
            continue
        if ln.startswith("Subtotal") and has_money and section:
            subtotals[section] = _amounts(ln)
            continue
        if section is None or SKIP.match(ln):
            continue
        m = LINE_DATE.match(ln)
        if not m or not has_money:
            continue
        day, mon, rest = int(m.group(1)), _month(m.group(2)), m.group(3)
        body = rest[:MONEY_START.search(rest).start()].strip()
        ars, usd = _amounts(rest)
        body = re.sub(r"\s+\d{4,}$", "", body)                      # nº de operación
        cuota = re.search(r"\s(\d{1,2})/(\d{1,2})$", body)
        if cuota:
            body = body[:cuota.start()].strip()
        when = date(_year_for(mon, close), mon, day)
        items.append({"section": section, "when": when, "desc": mask(body),
                      "cuota": (int(cuota.group(1)), int(cuota.group(2))) if cuota and int(cuota.group(2)) > 1 else (None, None),
                      "ars": ars, "usd": usd})
        s = sums.setdefault(section, [Decimal("0"), Decimal("0")])
        s[0] += ars; s[1] += usd
    if not items:
        raise ParseError("No se encontraron movimientos")

    rows: list[ParsedRow] = []
    for it in items:
        for cur, val in (("ARS", it["ars"]), ("USD", it["usd"])):
            if val == 0:
                continue
            n, tot = it["cuota"]
            if it["section"] in ("cons", "tax"):
                amount, row_date, purchase, hint = -val, due_date, it["when"], None
            elif it["section"] == "pay":
                amount, row_date, purchase, hint = val, it["when"], None, "card_payment"
            else:
                amount, row_date, purchase, hint = val, due_date, it["when"], "refund"
            rows.append(ParsedRow(date=row_date, purchase_date=purchase, description_raw=it["desc"], amount=amount,
                                  currency=cur, installment_number=n, installment_total=tot, kind_hint=hint))

    checks = [Check("rows_found", bool(rows), f"{len(rows)} filas"),
              Check("total_found", total is not None, "línea 'Total a pagar' presente")]
    if total is not None:
        prev = declared.get("prev", (Decimal("0"), Decimal("0")))
        for i, cur in enumerate(("ars", "usd")):
            g = lambda k: sums.get(k, [Decimal("0"), Decimal("0")])[i]  # noqa: E731
            exp = prev[i] + g("cons") + g("tax") - abs(g("pay")) - abs(g("adj"))
            checks.append(Check(f"total_{cur}", abs(exp - total[i]) <= TOL,
                                f"saldo anterior + movimientos = Total a pagar (dif {exp - total[i]:.2f})"))
    for i, cur in enumerate(("ars", "usd")):
        diffs = [abs(sums.get(k, [Decimal("0")] * 2)[i] - sub[i]) for k, sub in subtotals.items()]
        checks.append(Check(f"subtotal_{cur}", all(d <= TOL for d in diffs), "Σ de cada sección = 'Subtotal'"))
        diffs = [abs(sums.get(k, [Decimal("0")] * 2)[i] - v[i]) for k, v in declared.items() if k != "prev"]
        checks.append(Check(f"consolidado_{cur}", all(d <= TOL for d in diffs), "Σ de cada sección = 'Consolidado'"))
    return ParsedStatement(
        parser_key="mercadopago_card_pdf", rows=rows, currencies=sorted({r.currency for r in rows}) or ["ARS"],
        period_start=min((r.purchase_date for r in rows if r.purchase_date), default=None), period_end=due_date,
        statement_due_date=due_date, statement_period=due_date.strftime("%Y-%m"),
        declared_totals={"ARS": total[0] if total else None, "USD": total[1] if total else None,
                         "close_date": close.isoformat()},
        validation=checks, account_hint="MASTERCARD",
    )


class MercadoPagoCardPdf:
    key = "mercadopago_card_pdf"

    def detect(self, filename: str, head_bytes: bytes) -> bool:
        if not is_pdf(head_bytes):
            return False
        t = first_page_text(head_bytes)
        return "Tarjeta de crédito" in t and "Consolidado" in t and "Este es tu resumen" in t

    def parse(self, path, due_date: Optional[date] = None, year: Optional[int] = None, **_) -> ParsedStatement:
        with open_pdf(read_bytes(path)) as pdf:
            pages = []
            for pg in pdf.pages:
                t = pg.extract_text() or ""
                if "Este resumen pertenece a" in t:   # datos personales (CUIT/DNI/domicilio): no se leen
                    continue
                pages.append(t)
        return parse_text(pages, year=year, due_date=due_date)
