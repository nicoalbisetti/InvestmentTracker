import glob
import pathlib

import pytest

from app.expenses.parsers import get_parser

DOCS = pathlib.Path(__file__).resolve().parents[3] / "docs" / "expenses"
JULY = sorted(glob.glob(str(DOCS / "Resumen_de_cuenta_2025-07-01_*.pdf")))


@pytest.mark.skipif(not JULY, reason="resumen Mercado Pago jul-2025 no disponible")
def test_usd_purchase_balance_is_last_amount_not_peso_equivalent():
    st = get_parser("mercadopago_pdf").parse(JULY[0])
    assert st.checks_ok, [(c.name, c.detail) for c in st.validation if not c.ok]
    buy = next(r for r in st.rows if r.currency == "USD" and r.description_raw.startswith("Compra de dólares"))
    assert 0 < buy.balance_after < buy.amount * 100   # el saldo en USD, no el equivalente en pesos (~1000 veces el importe)
