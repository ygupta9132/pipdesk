from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, ForeignKey, Numeric, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..extensions import db
from ..utils.timeutil import iso, utcnow


class Commission(db.Model):
    """The CRM's commission on one trade."""

    __tablename__ = "commissions"
    __table_args__ = (
        # At most one commission per trade, so running the engine twice, or two
        # workers at once, can never charge the same trade twice.
        UniqueConstraint("trade_id", name="uq_commissions_trade"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    trade_id: Mapped[int] = mapped_column(
        ForeignKey("trades.id", ondelete="CASCADE"), nullable=False
    )
    # Copied from the trade so per-account reports do not need a join.
    broker_account_id: Mapped[int] = mapped_column(
        ForeignKey("broker_accounts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    lots: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    # The rate is stored with each row, so changing COMMISSION_PER_LOT later does
    # not silently rewrite what was already charged.
    rate_per_lot: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)

    trade: Mapped["Trade"] = relationship(back_populates="commission")  # noqa: F821
    broker_account: Mapped["BrokerAccount"] = relationship()  # noqa: F821

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "trade_id": self.trade_id,
            "broker_account_id": self.broker_account_id,
            "user_id": self.broker_account.user_id,
            "symbol": self.trade.symbol,
            "lots": str(self.lots),
            "rate_per_lot": str(self.rate_per_lot),
            "amount": str(self.amount),
            "currency": "USD",
            "created_at": iso(self.created_at),
        }
