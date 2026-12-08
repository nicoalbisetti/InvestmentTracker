from datetime import date

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.main  # noqa: F401  registra todos los modelos
from app.database import Base
from app.models.instrument import Instrument
from app.models.monthly_position import MonthlyPosition
from app.routers.positions import recalculate_stats


def _session():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def _inst(db, name, status, cache):
    inst = Instrument(name=name, type="renta_fija", status=status, custodian="XP",
                      currency="BRL", location="brasil",
                      current_balance_brl=cache, portfolio_pct=0.5, rank_1m=1)
    db.add(inst)
    db.flush()
    return inst


def test_instrumentos_sin_saldo_o_cerrados_pierden_el_saldo_en_cache():
    db = _session()
    vivo = _inst(db, "CDB vivo", "activo", 900.0)
    en_cero = _inst(db, "XP CONTA", "activo", 500.0)
    cerrado = _inst(db, "LCA vieja", "cerrado", 700.0)
    for inst, bal in ((vivo, 1000.0), (en_cero, 0.0), (cerrado, 0.0)):
        db.add(MonthlyPosition(instrument_id=inst.id, date=date(2026, 11, 1), balance_brl=bal))
    db.commit()

    recalculate_stats(db)

    db.refresh(vivo); db.refresh(en_cero); db.refresh(cerrado)
    assert vivo.current_balance_brl == 1000.0
    assert vivo.portfolio_pct == 1.0
    for inst in (en_cero, cerrado):
        assert inst.current_balance_brl == 0
        assert inst.portfolio_pct is None
        assert inst.rank_1m is None
