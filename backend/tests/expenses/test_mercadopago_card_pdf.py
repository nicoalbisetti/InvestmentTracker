import json
import pathlib
from datetime import date
from decimal import Decimal

import pytest

from app.expenses.parsers import NeedsDueDate, detect_parser, get_parser
from app.expenses.parsers.mercadopago_card_pdf import parse_text

REAL = pathlib.Path(__file__).resolve().parents[3] / "docs" / "expenses" / "resumen-tarjeta-mercado-pago-2026-10.pdf"
D = Decimal

# Texto sintético con el mismo esqueleto que el resumen real (sin datos personales)
PAGES = [
    "¡Hola, Titular Demo!\nEste es tu resumen de octubre Tarjeta de crédito\nTotal a pagar Fecha de cierre\n"
    "$ 1.00000 12 de octubre\nUS$ 000\nFecha de vencimiento\nEl mínimo a pagar es$ 10000 19 de octubre\n"
    "Consolidado\nSaldo del periodo anterior $ 500,00\nConsumos $ 900,00 US$ 10,00\nImpuestos e intereses $ 100,00\n"
    "Pagos anticipados $ 500,00 US$ 0,00\nAjustes y reembolsos $ 0,00 US$ 0,00\nTotal a pagar $ 1.000,00 US$ 10,00",
    "DETALLE DE MOVIMIENTOS\nConsumos\nCon tarjeta virtual\nFecha Descripción Cuota Operación Pesos Dólares\n"
    "3/oct COMERCIO DEMO 159728 $ 600,00\n"
    "28/sep TIENDA DEMO 3/6 004148 $ 300,00\n"
    "5/oct STREAMING DEMO 528264 US$ 10,00\n"
    "Subtotal $ 900,00 US$ 10,00\n"
    "Impuestos e intereses1\nFecha Descripción Pesos Dólares\n12/oct Impuesto al sello Buenos Aires $ 100,00\n"
    "¹ Los impuestos por consumos en moneda extranjera incluyen a todos los consumos.\nSubtotal $ 100,00 US$ 0,00\n"
    "Pagos anticipados\n20/sep Pago recibido $ 500,00\nSubtotal $ 500,00 US$ 0,00\n"
    "Ajustes y reembolsos\nNo tenés ajustes ni reembolsos\nTotal a pagar $ 1.000,00 US$ 10,00",
    "INFORMACIÓN ADICIONAL\nCiclo de facturación\nCierre actual 12 de octubre Vencimiento actual 19 de octubre\n"
    "Cierre próximo 12 de noviembre Vencimiento próximo 17 de noviembre",
]


def test_parse_synthetic():
    st = parse_text(PAGES, year=2026)
    assert st.checks_ok, [c for c in st.validation if not c.ok]
    assert (st.statement_due_date, st.statement_period, st.account_hint) == (date(2026, 10, 19), "2026-10", "MASTERCARD")
    by = {r.description_raw: r for r in st.rows}
    c = by["COMERCIO DEMO"]
    assert (c.amount, c.currency, c.date, c.purchase_date) == (D("-600.00"), "ARS", date(2026, 10, 19), date(2026, 10, 3))
    cuota = by["TIENDA DEMO"]
    assert (cuota.installment_number, cuota.installment_total, cuota.purchase_date) == (3, 6, date(2026, 9, 28))
    assert (by["STREAMING DEMO"].amount, by["STREAMING DEMO"].currency) == (D("-10.00"), "USD")
    assert by["Impuesto al sello Buenos Aires"].amount == D("-100.00")
    pay = by["Pago recibido"]
    assert (pay.amount, pay.kind_hint, pay.date) == (D("500.00"), "card_payment", date(2026, 9, 20))
    assert st.currencies == ["ARS", "USD"]


def test_year_rollover_dec_to_jan():
    pages = [p.replace("octubre", "diciembre").replace("/oct", "/dic") for p in PAGES]
    pages[2] = pages[2].replace("12 de diciembre Vencimiento actual 19 de diciembre", "29 de diciembre Vencimiento actual 6 de enero")
    pages[1] = pages[1].replace("12/dic", "29/dic")
    st = parse_text(pages, year=2026)          # cierra en diciembre de 2026, vence en enero de 2027
    assert st.statement_due_date == date(2027, 1, 6) and st.statement_period == "2027-01"
    assert next(r for r in st.rows if r.description_raw == "COMERCIO DEMO").purchase_date == date(2026, 12, 3)


def test_detects_broken_total():
    pages = [p.replace("Total a pagar $ 1.000,00", "Total a pagar $ 1.001,00") for p in PAGES]
    st = parse_text(pages, year=2026)
    assert not st.checks_ok


def test_no_personal_data_in_output():
    pages = PAGES + ["Este resumen pertenece a Titular Demo, CUIT 20123456789, DNI 12345678 y domicilio en CALLE 1."]
    st = parse_text(pages, year=2026)
    blob = json.dumps([r.description_raw for r in st.rows] + [c.detail for c in st.validation])
    assert "20123456789" not in blob and "12345678" not in blob


real = pytest.mark.skipif(not REAL.exists(), reason="docs/expenses no disponible")


@real
def test_real_statement():
    data = REAL.read_bytes()
    p = detect_parser(REAL.name, data)
    assert p is not None and p.key == "mercadopago_card_pdf"
    st = p.parse(REAL, year=2026)
    assert st.checks_ok, [c for c in st.validation if not c.ok]
    assert (st.statement_due_date, st.statement_period) == (date(2026, 10, 19), "2026-10")
    assert sorted((r.description_raw, r.amount) for r in st.rows) == [
        ("Impuesto al sello Buenos Aires", D("-254.61")), ("MERPAGO*MERCADOLIBRE", D("-21217.50"))]
    assert st.declared_totals["ARS"] == D("21472.11")


@real
def test_real_needs_year_without_hint():
    with pytest.raises(NeedsDueDate):
        get_parser("mercadopago_card_pdf").parse(REAL)


@pytest.mark.parametrize("old,new,check", [
    ("Subtotal $ 900,00 US$ 10,00", "Subtotal $ 901,00 US$ 10,00", "subtotal_ars"),
    ("Consumos $ 900,00 US$ 10,00", "Consumos $ 902,00 US$ 10,00", "consolidado_ars"),
    ("Impuestos e intereses $ 100,00", "Impuestos e intereses $ 99,00", "consolidado_ars"),
    ("Subtotal $ 900,00 US$ 10,00", "Subtotal $ 900,00 US$ 11,00", "subtotal_usd"),
])
def test_each_check_can_fail(old, new, check):
    st = parse_text([p.replace(old, new) for p in PAGES], year=2026)
    assert not next(c for c in st.validation if c.name == check).ok


ACCOUNT_PDF = REAL.parent / "Resumen_de_cuenta_2026-10-01_2026-10-31.pdf"


@real
@pytest.mark.skipif(not ACCOUNT_PDF.exists(), reason="extracto de cuenta no disponible")
def test_real_import_covers_account_payment(client, db):
    from app.expenses.models import ExpAccount, ExpTransaction
    from app.expenses.parsers import _pdf
    _pdf.first_page_text.cache_clear()

    def mk(**kw):
        body = dict(institution="Mercado Pago", country="AR", currency="ARS"); body.update(kw)
        r = client.post("/api/expenses/accounts", json=body); assert r.status_code == 201, r.text
        return r.json()["id"]

    wallet = mk(name="Mercado Pago", kind="wallet", parser_key="mercadopago_pdf")
    card = mk(name="Mastercard MP", kind="credit_card", parser_key="mercadopago_card_pdf", paid_from_account_id=wallet)
    up = lambda p: client.post("/api/expenses/imports", files={"file": (p.name, p.read_bytes())})
    b = up(ACCOUNT_PDF).json(); client.post(f"/api/expenses/imports/{b['id']}/confirm", json={})
    r = up(REAL)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["statement_period"] == "2026-10" and body["rows_total"] == 2 and all(c["ok"] for c in body["validation"])
    assert client.post(f"/api/expenses/imports/{body['id']}/confirm", json={}).status_code == 200
    db.expire_all()
    pay = db.query(ExpTransaction).filter_by(account_id=wallet, amount=-21472.11).one()
    assert pay.kind == "card_payment" and pay.statement_batch_id == body["id"]
    assert db.query(ExpTransaction).filter_by(account_id=card).count() == 2
    assert up(REAL).status_code == 409
