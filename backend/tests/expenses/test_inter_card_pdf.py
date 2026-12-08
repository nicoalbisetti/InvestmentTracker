import json
import pathlib
from datetime import date
from decimal import Decimal

import pytest

from app.expenses.models import ExpAccount, ExpTransaction
from app.expenses.parsers import _pdf, detect_parser, get_parser
from app.expenses.parsers.inter_card_pdf import InterCardPdf, parse_pages
from app.expenses.parsers.base import ParseError
from app.expenses.services import importer, linking
from tests.expenses.pdf_builder import build_pdf

DUMP = pathlib.Path(__file__).resolve().parents[3] / "docs" / "expenses" / "_inter_dump"
D = Decimal

HEADER = "0000****0000 20/03/2026 R$ 168,38"
PAGES = [
    "Resumo da fatura\nTotal da sua fatura\nData de Vencimento\n20/03/2026",
    f"NOMBRE FICTICIO\n{HEADER}\nDespesas do mês Valor antecipado Fatura atual\n"
    "Despesas do mês R$ 168,38\nValor total de juros e encargos R$ 0,00\nValor antecipado R$ 0,00\nFatura atual R$ 168,38",
    f"NOMBRE FICTICIO\n{HEADER}\nDespesas da fatura\nCARTÃO 0000****1111\nData Movimentação Beneficiário Valor\n"
    "20 de fev. 2026 PAGTO DEBITO AUTOMATICO - + R$ 125,58\nTotal CARTÃO 0000****1111 R$ 0,00\n"
    "CARTÃO 0000****2222\nData Movimentação Beneficiário Valor\n"
    "01 de mar. 2026 STREAMING DEMO - R$ 29,90\n10 de mar. 2026 STREAMING DEMO - R$ 44,90\nTotal CARTÃO 0000****2222 R$ 74,80\n"
    "CARTÃO 0000****3333\nData Movimentação Beneficiário Valor\n"
    "02 de mar. 2026 TIENDA DEMO - R$ 36,90\n03 de mar. 2026 SEGURO DEMO Parc5 - R$ 50,78\n05 de mar. 2026 DEVOLUCION DEMO - + R$ 5,90\n"
    "Total CARTÃO 0000****3333 R$ 87,68",
]
# NB: 36,90 + 50,78 = 87,68 (el crédito de 5,90 no entra en 'Total CARTÃO'); 74,80 + 87,68 = 162,48 ≠ 168,38 -> se ajusta abajo


def good_pages(total="162,48"):
    return [p.replace("168,38", total) for p in PAGES]


def test_parse_pages_and_build():
    st = InterCardPdf().build(parse_pages(good_pages()))
    assert st.checks_ok, [c for c in st.validation if not c.ok]
    assert (st.statement_due_date, st.statement_period, st.account_hint) == (date(2026, 3, 20), "2026-03", "INTER")
    assert st.declared_totals["statement_total"] == D("162.48")
    pay = [r for r in st.rows if r.kind_hint == "card_payment"]
    assert len(pay) == 1 and pay[0].amount == D("125.58") and pay[0].date == date(2026, 2, 20)   # pago de la fatura anterior, con su fecha real
    spend = [r for r in st.rows if r.kind_hint is None]
    assert [r.amount for r in spend] == [D("-29.90"), D("-44.90"), D("-36.90"), D("-50.78")]
    assert all(r.date == date(2026, 3, 20) for r in spend) and spend[0].purchase_date == date(2026, 3, 1)
    assert "Parc5" in spend[3].description_raw and not spend[3].description_raw.endswith("-")
    ref = [r for r in st.rows if r.kind_hint == "refund"]
    assert len(ref) == 1 and ref[0].amount == D("5.90")


def test_card_numbers_are_not_persisted():
    st = InterCardPdf().build(parse_pages(good_pages()))
    blob = json.dumps([r.description_raw for r in st.rows]) + json.dumps([c.__dict__ for c in st.validation])
    assert "0000****" not in blob and "NOMBRE" not in blob


def test_reconciliation_failures_detected():
    # el total del resumen no coincide con la suma de consumos
    bad = InterCardPdf().build(parse_pages(good_pages("168,38")))
    assert {"sum_expenses", "total_consistent"} & {c.name for c in bad.validation if not c.ok}
    # un 'Total CARTÃO' que no cierra
    pages = good_pages(); pages[2] = pages[2].replace("R$ 87,68", "R$ 88,68")
    assert "card_totals" in {c.name for c in InterCardPdf().build(parse_pages(pages)).validation if not c.ok}


def test_missing_due_date_is_an_error():
    with pytest.raises(ParseError):
        InterCardPdf().build(parse_pages(["Resumo da fatura"]))


# ---------- PDF sintético y clave ----------
def synthetic_pdf() -> bytes:
    pages = []
    for text in good_pages():
        lines = text.splitlines()
        pages.append({"texts": [(24, 30 + 12 * i, ln) for i, ln in enumerate(lines)]})
    return build_pdf(pages)


def test_detect_and_parse_synthetic_pdf(tmp_path):
    data = synthetic_pdf()
    f = tmp_path / "x.pdf"; f.write_bytes(data)
    assert detect_parser("cualquier.pdf", data).key == "inter_card_pdf"
    st = get_parser("inter_card_pdf").parse(f)
    assert st.checks_ok and len(st.rows) == 6


class _Encrypted:
    """Simula un PDF cifrado: pdfplumber sólo lo abre con la clave correcta."""
    def __init__(self, real_open, password):
        self.real_open, self.password = real_open, password

    def __call__(self, stream, *a, password="", **kw):
        if password != self.password:
            from pdfminer.pdfdocument import PDFPasswordIncorrect
            from pdfplumber.utils.exceptions import PdfminerException
            raise PdfminerException(PDFPasswordIncorrect())
        return self.real_open(stream, *a, **kw)


@pytest.fixture
def encrypted(monkeypatch, tmp_path):
    import pdfplumber
    _pdf.first_page_text.cache_clear()
    monkeypatch.setattr(_pdf.pdfplumber, "open", _Encrypted(pdfplumber.open, "s3cret"))
    monkeypatch.delenv("INTER_PDF_PASSWORD", raising=False)
    f = tmp_path / "x.pdf"; f.write_bytes(synthetic_pdf())
    yield f
    _pdf.first_page_text.cache_clear()


def test_password_from_environment(encrypted, monkeypatch):
    data = encrypted.read_bytes()
    assert _pdf.is_encrypted(data) and detect_parser("x.pdf", data) is None        # sin clave no se reconoce
    monkeypatch.setenv("INTER_PDF_PASSWORD", "s3cret")
    assert detect_parser("x.pdf", data).key == "inter_card_pdf"
    assert get_parser("inter_card_pdf").parse(encrypted).checks_ok


def test_password_as_option_and_wrong_password_never_leaks(encrypted, monkeypatch):
    assert get_parser("inter_card_pdf").parse(encrypted, pdf_password="s3cret").checks_ok
    monkeypatch.setenv("INTER_PDF_PASSWORD", "mala-clave-visible")
    with pytest.raises(ParseError) as e:
        get_parser("inter_card_pdf").parse(encrypted)
    assert "mala-clave-visible" not in str(e.value) and "clave" in str(e.value)


def test_importer_explains_encrypted_pdf_without_password(encrypted, db):
    db.add(ExpAccount(name="Inter tarjeta", institution="Inter", country="BR", kind="credit_card", currency="BRL",
                      parser_key="inter_card_pdf")); db.commit()
    with pytest.raises(importer.ImportError_) as e:
        importer.create_preview(db, encrypted.read_bytes(), "Fatura.pdf")
    assert e.value.status == 422 and "INTER_PDF_PASSWORD" in e.value.detail


# ---------- conciliación con la cuenta ----------
def test_statement_links_to_account_debit_and_inside_payment(client, db, tmp_path, monkeypatch):
    _pdf.first_page_text.cache_clear()
    from datetime import date as D_
    pay = ExpAccount(name="Inter cuenta", institution="Inter", country="BR", kind="bank", currency="BRL"); db.add(pay); db.commit()
    db.add(ExpAccount(name="Inter tarjeta", institution="Inter", country="BR", kind="credit_card", currency="BRL",
                      parser_key="inter_card_pdf", paid_from_account_id=pay.id)); db.commit()
    debit = ExpTransaction(account_id=pay.id, date=D_(2026, 3, 20), description_raw='Pagamento efetuado: "Debito Automatico Fatura Cartao Inter"',
                           amount=-162.48, amount_brl=-162.48, currency="BRL", kind="card_payment", dedup_hash="deb1")
    prev = ExpTransaction(account_id=pay.id, date=D_(2026, 2, 20), description_raw='Pagamento efetuado: "Debito Automatico Fatura Cartao Inter"',
                          amount=-125.58, amount_brl=-125.58, currency="BRL", kind="card_payment", dedup_hash="deb0")
    db.add_all([debit, prev]); db.commit()
    r = client.post("/api/expenses/imports", files={"file": ("Fatura.pdf", synthetic_pdf())})
    assert r.status_code == 200, r.text
    assert all(c["ok"] for c in r.json()["validation"])
    client.post(f"/api/expenses/imports/{r.json()['id']}/confirm", json={})
    db.expire_all()
    assert debit.statement_batch_id is not None and linking.is_exact_statement_link(db, debit)     # débito = total de la fatura
    assert prev.transfer_group_id is not None                                                      # pago interno de la fatura = débito anterior
    inner = db.query(ExpTransaction).filter_by(kind="card_payment", account_id=db.query(ExpAccount).filter_by(name="Inter tarjeta").one().id).one()
    assert inner.transfer_group_id == prev.transfer_group_id and inner.amount == 125.58


# ---------- facturas reales (volcados de texto locales; se saltea si no existen) ----------
def _pages_of(path):
    t = path.read_text(encoding="utf-8")
    return [p.split("--- texto ---", 1)[1].split("--- palabras", 1)[0] for p in t.split("===== PÁGINA ")[1:]]


@pytest.mark.skipif(not DUMP.exists(), reason="volcados de facturas Inter no disponibles")
def test_real_inter_statements_all_green_and_chained():
    files = sorted(DUMP.glob("Fatura*.txt"))
    if not files:
        pytest.skip("sin volcados")
    stmts = sorted((InterCardPdf().build(parse_pages(_pages_of(f))) for f in files), key=lambda s: s.statement_due_date)
    assert all(s.checks_ok for s in stmts), [(s.statement_due_date, [c.name for c in s.validation if not c.ok]) for s in stmts]
    # el pago de cada fatura es el total de la anterior cuando son consecutivas
    for a, b in zip(stmts, stmts[1:]):
        gap = (b.statement_due_date.year - a.statement_due_date.year) * 12 + b.statement_due_date.month - a.statement_due_date.month
        if gap == 1:
            pay = [r for r in b.rows if r.kind_hint == "card_payment"]
            assert pay and abs(pay[0].amount - a.declared_totals["statement_total"]) <= D("0.01")
