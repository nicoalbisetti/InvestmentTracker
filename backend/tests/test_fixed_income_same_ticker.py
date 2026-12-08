from datetime import date

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.models.annual_summary, app.models.equity_trade, app.models.import_log  # noqa: F401,E401
import app.models.instrument_code_mapping, app.models.market_rate, app.models.portfolio_snapshot  # noqa: F401,E401
import app.models.provento, app.models.provento_forecast, app.models.provento_item  # noqa: F401,E401
import app.models.quote, app.models.transaction  # noqa: F401,E401
from app.database import Base
from app.models.instrument import Instrument
from app.models.monthly_position import MonthlyPosition
from app.schemas.fixed_income_import import ImportConfig, ParsedInstrument
from app.services.fixed_income_importer import apply_import, compute_diff

PERIOD = date(2026, 11, 1)


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


def _instrument(name, custodian, ticker="CRA0220079D"):
    return Instrument(name=name, ticker=ticker, type="renta_fija", asset_class="CRA", currency="BRL",
                      status="activo", location="brasil", custodian=custodian)


def _parsed(custodian, qty, value):
    return ParsedInstrument(produto="CRA - BRF", codigo="CRA0220079D", tipo="CRA", emissor="BRF", custodian=custodian,
                            custodian_override=custodian, quantidade=qty, valor_brl=value, in_liquidation=False)


def test_same_ticker_one_instrument_per_custodian(db):
    santander = _instrument("CRA BRF Jul 2032", "SANTANDER")
    xp = _instrument("CRA BRF Jul 2032 XP", "XP")
    db.add_all([santander, xp])
    db.flush()
    db.add_all([
        MonthlyPosition(instrument_id=santander.id, date=PERIOD, balance_brl=46005.0),
        MonthlyPosition(instrument_id=xp.id, date=PERIOD, balance_brl=45462.0),
    ])
    db.commit()

    parsed = [_parsed("SANTANDER", 48.0, 46462.56), _parsed("XP", 46.0, 44526.62)]
    config = ImportConfig()
    diff = compute_diff(parsed, PERIOD, config, db)
    by_custodian = {d.custodian: d for d in diff if d.codigo == "CRA0220079D"}
    assert by_custodian["SANTANDER"].instrument_id == santander.id
    assert by_custodian["XP"].instrument_id == xp.id
    assert by_custodian["SANTANDER"].valor_anterior_brl == 46005.0
    assert by_custodian["XP"].valor_anterior_brl == 45462.0

    apply_import(diff, parsed, PERIOD, config, [], db)

    rows = db.query(MonthlyPosition).filter(MonthlyPosition.date == PERIOD).all()
    assert len(rows) == 2
    assert all(r.custodian_override is None for r in rows)
    balances = {r.instrument_id: (r.balance_brl, r.quantity) for r in rows}
    assert balances[santander.id] == (46462.56, 48.0)
    assert balances[xp.id] == (44526.62, 46.0)
