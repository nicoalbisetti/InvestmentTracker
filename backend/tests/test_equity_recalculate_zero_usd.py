from datetime import date

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.main  # noqa: F401  registra todos los modelos
from app.database import Base
from app.models.equity_trade import EquityTrade
from app.models.instrument import Instrument
from app.models.monthly_position import MonthlyPosition
from app.services.equity_recalculate import recalculate_equity_positions


def _session():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def test_venta_total_pone_balance_usd_en_cero_en_instrumento_brl():
    db = _session()
    inst = Instrument(name="VILG12", ticker="VILG11", type="fii", status="activo",
                      custodian="XP", currency="BRL", location="brasil")
    db.add(inst)
    db.flush()
    db.add(MonthlyPosition(instrument_id=inst.id, date=date(2026, 4, 1), balance_brl=71000.0,
                           balance_usd=14000.0, quantity=689.0, unit_price=103.0))
    db.add(MonthlyPosition(instrument_id=inst.id, date=date(2026, 5, 1), balance_brl=71000.0,
                           balance_usd=14000.0, quantity=689.0, unit_price=103.0))
    db.add(EquityTrade(instrument_id=inst.id, date=date(2026, 5, 15), trade_type="venta",
                       quantity=689.0, price=101.0, amount_brl=69589.0))
    db.flush()

    recalculate_equity_positions(inst.id, date(2026, 5, 15), db)

    may = db.query(MonthlyPosition).filter_by(instrument_id=inst.id, date=date(2026, 5, 1)).one()
    assert may.quantity == 0
    assert may.balance_brl == 0
    assert may.balance_usd == 0


def test_venta_total_sin_unit_price_tambien_limpia_saldos():
    db = _session()
    inst = Instrument(name="PATL11", ticker="PATL11", type="fii", status="activo",
                      custodian="XP", currency="BRL", location="brasil")
    db.add(inst)
    db.flush()
    db.add(MonthlyPosition(instrument_id=inst.id, date=date(2026, 4, 1), balance_brl=9945.0,
                           balance_usd=2007.0, quantity=150.0, unit_price=66.3))
    db.add(MonthlyPosition(instrument_id=inst.id, date=date(2026, 5, 1), balance_brl=9945.0,
                           balance_usd=2007.0, quantity=150.0, unit_price=None))
    db.add(EquityTrade(instrument_id=inst.id, date=date(2026, 5, 11), trade_type="venta",
                       quantity=150.0, price=64.3, amount_brl=9645.0))
    db.flush()

    recalculate_equity_positions(inst.id, date(2026, 5, 11), db)

    may = db.query(MonthlyPosition).filter_by(instrument_id=inst.id, date=date(2026, 5, 1)).one()
    assert may.quantity == 0
    assert may.balance_brl == 0
    assert may.balance_usd == 0
