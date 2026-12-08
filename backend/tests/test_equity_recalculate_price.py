from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd

from app.services.equity_recalculate import _fetch_month_end_price


def _instrument():
    return SimpleNamespace(ticker="ITUB4", type="accion", location="brasil", currency="BRL")


def test_fetch_price_ignores_trailing_nan_close():
    """Yahoo devuelve una fila con Close=NaN para el día en curso sin cierre."""
    hist = pd.DataFrame({"Close": [39.52, 38.67, float("nan")]})
    with patch("yfinance.Ticker") as ticker:
        ticker.return_value.history.return_value = hist
        assert _fetch_month_end_price(_instrument(), date(2026, 11, 3)) == 38.67


def test_fetch_price_all_nan_returns_none():
    hist = pd.DataFrame({"Close": [float("nan")]})
    with patch("yfinance.Ticker") as ticker:
        ticker.return_value.history.return_value = hist
        assert _fetch_month_end_price(_instrument(), date(2026, 11, 3)) is None
