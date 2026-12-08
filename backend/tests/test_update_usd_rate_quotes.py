from datetime import date
from unittest.mock import patch

import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.models.annual_summary, app.models.equity_trade, app.models.import_log  # noqa: F401,E401
import app.models.instrument_code_mapping, app.models.market_rate, app.models.portfolio_snapshot  # noqa: F401,E401
import app.models.provento, app.models.provento_forecast, app.models.provento_item  # noqa: F401,E401
import app.models.quote, app.models.transaction  # noqa: F401,E401
from app.database import Base
from app.models.quote import Quote
from app.routers.positions import update_usd_rate


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


def _yahoo(rate):
    return patch("yfinance.Ticker", return_value=type("T", (), {"history": lambda self, **kw: pd.DataFrame({"Close": [rate]})})())


def test_update_usd_rate_creates_quote_for_month(db):
    with _yahoo(5.5055):
        result = update_usd_rate(month="2026-11", db=db)
    assert result["updated"] is True
    quote = db.query(Quote).filter(Quote.date == date(2026, 11, 1)).one()
    assert quote.usd_brl == pytest.approx(5.5055)


def test_update_usd_rate_overwrites_stale_quote(db):
    db.add(Quote(date=date(2026, 10, 1), usd_brl=5.16))
    db.commit()
    with _yahoo(5.4397):
        update_usd_rate(month="2026-10", db=db)
    assert db.query(Quote).filter(Quote.date == date(2026, 10, 1)).one().usd_brl == pytest.approx(5.4397)
