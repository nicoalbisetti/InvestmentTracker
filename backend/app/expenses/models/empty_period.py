from datetime import datetime

from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, UniqueConstraint

from app.expenses.db import ExpBase


class ExpEmptyPeriod(ExpBase):
    """Mes marcado a mano como "sin movimientos" para una cuenta: no hay extracto que importar (o el importado
    no tiene movimientos en el resto del mes), así que no cuenta como pendiente."""
    __tablename__ = "exp_empty_periods"
    __table_args__ = (UniqueConstraint("account_id", "period", name="uq_exp_empty_period"),)

    id = Column(Integer, primary_key=True)
    account_id = Column(Integer, ForeignKey("exp_accounts.id", ondelete="CASCADE"), nullable=False, index=True)
    period = Column(String, nullable=False)  # YYYY-MM
    created_at = Column(DateTime, default=datetime.utcnow)
