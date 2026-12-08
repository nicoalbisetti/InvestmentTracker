"""La importación de renta fija deja consistentes el saldo en USD y el total del mes."""
import importlib
import pkgutil
from datetime import date

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import app.models
from app.database import Base
from app.models.instrument import Instrument
from app.models.monthly_position import MonthlyPosition
from app.models.portfolio_snapshot import PortfolioSnapshot
from app.schemas.fixed_income_import import DiffItem, ImportConfig, ParsedInstrument
from app.services.fixed_income_importer import apply_import

for _m in pkgutil.iter_modules(app.models.__path__):
    importlib.import_module(f"app.models.{_m.name}")

PERIOD = date(2026, 11, 1)
RATE = 5.0


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine, autoflush=False) as session:
        yield session


def _instrument(db, name="CDB Prueba", ticker="CDB1"):
    inst = Instrument(name=name, ticker=ticker, type="renta_fija", custodian="XP", currency="BRL", status="activo")
    db.add(inst)
    db.flush()
    return inst


def _snapshot(db, total_brl, usd_rate=RATE):
    snap = PortfolioSnapshot(date=PERIOD, total_brl=total_brl, usd_rate=usd_rate)
    db.add(snap)
    db.commit()
    return snap


def _import(db, instrument_id, value, status="UPDATED"):
    parsed = ParsedInstrument(
        codigo="CDB1", produto="CDB Prueba", tipo="CDB", emissor="Banco", custodian="XP",
        custodian_override=None, indexador=None, emissao=None, vencimento=None,
        quantidade=None, unit_price=None, valor_brl=value, capital_invested=None, in_liquidation=False,
    )
    item = DiffItem(
        status=status, codigo="CDB1", nome="CDB Prueba", tipo="CDB", emissor="Banco", custodian="XP",
        custodian_override=None, in_liquidation=False, instrument_id=instrument_id, warnings=[],
    )
    return apply_import([item], [parsed], PERIOD, ImportConfig(), [], db)


def _position(db, instrument_id):
    return db.query(MonthlyPosition).filter_by(instrument_id=instrument_id, date=PERIOD).one()


def test_import_updates_month_total(db):
    inst = _instrument(db)
    db.add(MonthlyPosition(instrument_id=inst.id, date=PERIOD, balance_brl=1000.0, balance_usd=200.0, usd_rate=RATE))
    snap = _snapshot(db, total_brl=1000.0)

    _import(db, inst.id, 1500.0)

    db.refresh(snap)
    assert snap.total_brl == 1500.0
    assert snap.total_usd == 300.0


def test_import_recalculates_usd_balance(db):
    inst = _instrument(db)
    db.add(MonthlyPosition(instrument_id=inst.id, date=PERIOD, balance_brl=1000.0, balance_usd=200.0, usd_rate=RATE))
    _snapshot(db, total_brl=1000.0)

    _import(db, inst.id, 1500.0)

    assert _position(db, inst.id).balance_usd == 300.0


def test_new_position_takes_month_rate(db):
    inst = _instrument(db)
    _snapshot(db, total_brl=0.0)

    _import(db, inst.id, 1500.0)

    pos = _position(db, inst.id)
    assert (pos.usd_rate, pos.balance_usd) == (RATE, 300.0)


def test_without_rate_does_not_keep_stale_usd(db):
    inst = _instrument(db)
    db.add(MonthlyPosition(instrument_id=inst.id, date=PERIOD, balance_brl=1000.0, balance_usd=200.0))
    db.commit()

    _import(db, inst.id, 1500.0)

    assert _position(db, inst.id).balance_usd is None
    assert db.query(PortfolioSnapshot).filter_by(date=PERIOD).one().total_brl == 1500.0
