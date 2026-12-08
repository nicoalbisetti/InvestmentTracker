import glob
import os
import pathlib
from datetime import date
from decimal import Decimal

import pytest

from app.expenses.parsers import detect_parser, get_parser
from app.expenses.parsers.santander_br_card_pdf import SantanderBrCardPdf, parse_pages

DOCS = pathlib.Path(__file__).resolve().parents[3] / "docs" / "expenses"
D = Decimal

PAGES = [
    "NOMBRE FICTICIO - 0000 00XX XXX0 000\n"
    "Esse cartão é emitido pelo Banco Santander sob licença da American Express.\n"
    "pagamentosrealizadosaté10/02. R$1.602,10 20/02/2025 10/03/2025\nResumo da Fatura\n"
    "Fat. Anterior Saldo Anterior 2.000,00\nFat. Atual (+) Total Despesas/Débitos no Brasil 1.600,07\n"
    "Fat. Atual (+) Total Despesas/Débitos no Exterior 2,03\nFat. Anterior (-) Total de Pagamentos/Créditos 2.000,00\n"
    "2 Parcelamento da Fatura 12x de R$100,00 Fat. Atual (=) Saldo desta Fatura 1.602,10",
    "Detalhamento Da Fatura\nNOMBRE FICTICIO - 0000 00XX XXX0 000\nLançamentos e Despesas\nData Descrição Parcela R$ US$\n"
    "20/01 PAGBOLETOBANCARIO - 2.000,00\n10/02 CUSTOTRANS.EXTERIOR-IOF 0,07\nVALOR TOTAL -1.999,93\n"
    "NOMBRE FICTICIO - 0000 00XX XXX1 111\nLançamentos e Despesas\nData Descrição Parcela R$ US$\n"
    "05/10 TIENDADEMO 05/06 1.000,00\n08/10 OTRATIENDA 04/12 600,00\nVALOR TOTAL 1.600,00\n"
    "NOMBRE FICTICIO - 0000 00XX XXX2 222\nLançamentos e Despesas\nData Descrição Parcela R$ US$\n"
    "06/02 SERVICIOEXTERIOR 2,03 0,33\nCâmbioUS$6,14\nVALOR TOTAL 2,03\nSaldodepontosdisponíveis:0",
]


def test_parse_synthetic_statement():
    st = SantanderBrCardPdf().build(parse_pages(PAGES))
    assert st.checks_ok, [c for c in st.validation if not c.ok]
    assert st.statement_due_date == date(2025, 2, 20) and st.statement_period == "2025-02"
    assert len(st.rows) == 5
    pay = next(r for r in st.rows if r.kind_hint == "card_payment")
    assert pay.amount == D("2000.00") and pay.date == date(2025, 1, 20)
    inst = next(r for r in st.rows if r.description_raw == "TIENDADEMO")
    assert inst.amount == D("-1000.00") and inst.date == date(2025, 2, 20)
    assert inst.purchase_date == date(2024, 10, 5) and (inst.installment_number, inst.installment_total) == (5, 6)
    abroad = next(r for r in st.rows if r.description_raw == "SERVICIOEXTERIOR")
    assert abroad.amount == D("-2.03") and abroad.purchase_date == date(2025, 2, 6)


def test_wrong_totals_fail_checks():
    pages = [PAGES[0].replace("Saldo desta Fatura 1.602,10", "Saldo desta Fatura 1.500,00"), PAGES[1]]
    st = SantanderBrCardPdf().build(parse_pages(pages))
    assert not st.checks_ok and "total_consistent" in [c.name for c in st.validation if not c.ok]


def test_registered_and_not_confused_with_other_parsers():
    assert get_parser("santander_br_card_pdf").key == "santander_br_card_pdf"
    assert not SantanderBrCardPdf().detect("x.pdf", b"%PDF-1.4 no es un pdf valido")


REAL = sorted(glob.glob(str(DOCS / "*.pdf")))   # se filtran por contenido: sólo las faturas Santander BR AMEX


@pytest.mark.skipif(not REAL, reason="faturas Santander BR AMEX no disponibles")
def test_real_statements_all_green_and_chained():
    stmts = []
    for f in REAL:
        data = pathlib.Path(f).read_bytes()
        parser = detect_parser(os.path.basename(f), data)
        if parser is None or parser.key != "santander_br_card_pdf":
            continue
        stmts.append(get_parser("santander_br_card_pdf").parse(f))
    if not stmts:
        pytest.skip("faturas Santander BR AMEX no disponibles")
    assert all(s.checks_ok for s in stmts), [(s.statement_due_date, [c.name for c in s.validation if not c.ok]) for s in stmts]
    by_due = {s.statement_due_date: s for s in stmts}
    # cuando hay dos faturas consecutivas, el pago de la segunda es el total de la primera
    for a, b in [(date(2025, 1, 20), date(2025, 2, 20)), (date(2025, 2, 20), date(2025, 3, 20))]:
        pay = next(r for r in by_due[b].rows if r.kind_hint == "card_payment")
        assert pay.amount == by_due[a].declared_totals["statement_total"]
