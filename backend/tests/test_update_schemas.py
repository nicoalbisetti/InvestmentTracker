import datetime

from app.schemas.equity_trade import EquityTradeUpdate
from app.schemas.transaction import TransactionUpdate


def test_transaction_update_accepts_date():
    # Regresión: el campo `date` sombreaba el tipo `date` y toda edición con fecha daba 422.
    u = TransactionUpdate(date="2026-03-31", notes="x")
    assert u.date == datetime.date(2026, 3, 31)


def test_equity_trade_update_accepts_date():
    u = EquityTradeUpdate(date="2026-03-31")
    assert u.date == datetime.date(2026, 3, 31)
