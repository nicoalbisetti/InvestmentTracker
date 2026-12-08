import pathlib
from datetime import date
from decimal import Decimal

import pytest

from app.expenses.parsers import detect_parser
from app.expenses.parsers.santander_ar_card_v2 import is_new_layout, parse_text

REAL = pathlib.Path(__file__).resolve().parents[3] / "docs" / "expenses"
D = Decimal

PAGES = [
    "Resumen Visa\nN° 000000001\nTotal a pagar\n$ 1.000,00 U$S 2,00 $ 100,00\nPeríodo\nPeríodo de consumos\n"
    "Cierre Vencimiento Cierre Vencimiento Próximo Próximo\nanterior anterior actual actual cierre vencimiento\n"
    "27/08/26 07/09/26 01/10/26 13/10/26 29/10/26 11/11/26\nCopia fiel de carácter informativo 1 de 2",
    "Tarjetas incluidas en el resumen\nTerminada en 0000\nde Titular Demo\n"
    "Pago anterior y devoluciones\nFecha Descripción Monto en pesos Monto en dólares\n"
    "07/09/26 Saldo anterior $ 500,00 U$S 1,00\n"
    "Su pago en pesos 650,00 tc1500,000 -$ 500,00 -U$S 1,00\n"
    "Saldo del resumen anterior $ 0,00 U$S 0,00\n"
    "Movimientos de Titular Demo\nVisa crédito terminada en 0000\n"
    "Fecha Descripción Cuota Comprobante Monto en pesos Monto en dólares\n"
    "09/05/26 Tienda demo 5 de 9 004148 $ 100,00\n"
    "Otra tienda 003259 $ 200,00\n"
    "Copia fiel de carácter informativo 2 de 2",
    "Fecha Descripción Cuota Comprobante Monto en pesos Monto en dólares\n"
    "02/09/26 Streaming demo 99jgnd2t 528264 U$S 2,00\n"
    "Pago referencia 1000000001 20234 009287 $ 300,00\n"
    "000000000000001\n"
    "Subtotal de Titular Demo $ 600,00 U$S 2,00\n"
    "Impuestos, intereses y percepciones\nFecha Descripción Monto en pesos Monto en dólares\n"
    "01/10/26 Impuesto de sellos $ $ 300,00\nDb iva $ 21% $ 100,00\n"
    "Total a pagar $ 1.000,00 U$S 2,00\nMínimo a pagar $ 100,00",
]


def test_parse_synthetic_new_layout():
    assert is_new_layout(PAGES[0])
    st = parse_text(PAGES)
    assert st.checks_ok, [c for c in st.validation if not c.ok]
    assert (st.statement_due_date, st.statement_period, st.account_hint) == (date(2026, 10, 13), "2026-10", "VISA")
    pay = [r for r in st.rows if r.kind_hint == "card_payment"]
    assert [(r.amount, r.currency, r.date) for r in pay] == [(D("650.00"), "ARS", date(2026, 9, 7))]  # pesos realmente debitados
    spend = [r for r in st.rows if r.kind_hint is None]
    assert [(r.amount, r.currency) for r in spend] == [(D("-100.00"), "ARS"), (D("-200.00"), "ARS"), (D("-2.00"), "USD"),
                                                         (D("-300.00"), "ARS"), (D("-300.00"), "ARS"), (D("-100.00"), "ARS")]
    first = spend[0]
    assert (first.installment_number, first.installment_total, first.purchase_date, first.date) == (5, 9, date(2026, 5, 9), date(2026, 10, 13))
    assert spend[1].purchase_date == date(2026, 5, 9)          # la fecha se arrastra a la línea siguiente
    assert "1000000001" not in " ".join(r.description_raw for r in st.rows)


def test_amex_title_and_loose_credit():
    pages = [p.replace("Resumen Visa", "Resumen American Express") for p in PAGES]
    pages[1] = pages[1].replace(
        "Saldo del resumen anterior $ 0,00 U$S 0,00",
        "20/09/26 Bonificacion promocion -$ 50,00\nSaldo del resumen anterior * -$ 50,00 U$S 0,00")
    pages[2] = pages[2].replace("Total a pagar $ 1.000,00", "Total a pagar $ 950,00")
    st = parse_text(pages)
    assert st.checks_ok, [c for c in st.validation if not c.ok]
    assert st.account_hint == "AMEX"
    bonus = [r for r in st.rows if "Bonificacion" in r.description_raw]
    assert [(r.amount, r.kind_hint, r.date, r.purchase_date) for r in bonus] == [(D("50.00"), "refund", date(2026, 10, 13), date(2026, 9, 20))]


def test_reconciliation_failure_detected():
    bad = [p.replace("Subtotal de Titular Demo $ 600,00", "Subtotal de Titular Demo $ 650,00") for p in PAGES]
    st = parse_text(bad)
    assert not st.checks_ok and any(c.name == "subtotal_ars" and not c.ok for c in st.validation)


def test_old_layout_is_not_new():
    assert not is_new_layout("RESUMEN DE CUENTA\nSantander Río\nVISA\nCIERRE 28 May 26VENCIMIENTO 08 Jun 26")


@pytest.mark.skipif(not list(REAL.glob("Resumen *- *-2026.pdf")), reason="extractos reales no disponibles")
def test_real_new_layout_statements_all_green():
    for f in sorted(REAL.glob("Resumen Visa - *.pdf")) + sorted(REAL.glob("Resumen American Express - *.pdf")):
        data = f.read_bytes()
        if data[:5] != b"%PDF-":  # envuelto en un SOAP multipart del banco: no es un PDF suelto
            continue
        parser = detect_parser(f.name, data)
        assert parser is not None and parser.key == "santander_ar_card_pdf", f.name
        st = parser.parse(f)
        assert st.checks_ok, (f.name, [c for c in st.validation if not c.ok])
