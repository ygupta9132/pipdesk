from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, Numeric, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..extensions import db
from ..utils.timeutil import iso, utcnow


class Trade(db.Model):
    """One MT5 deal (a buy or a sell execution) on a broker account.

    MT5 has orders (requests), deals (executions) and positions (what is open).
    A deal is the record of something actually traded, so it is what a
    commission is charged on, and its ticket is a stable id for de-duplication.
    """

    __tablename__ = "trades"
    __table_args__ = (
        # The duplicate guard: the same MT5 deal can never be stored twice for an
        # account, however many times or however concurrently it is synced.
        UniqueConstraint("broker_account_id", "deal_ticket", name="uq_trades_account_deal"),
        Index("ix_trades_account_executed", "broker_account_id", "executed_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    broker_account_id: Mapped[int] = mapped_column(
        ForeignKey("broker_accounts.id", ondelete="CASCADE"), nullable=False
    )
    deal_ticket: Mapped[int] = mapped_column(BigInteger, nullable=False)
    order_ticket: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    position_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    side: Mapped[str] = mapped_column(String(4), nullable=False)    # buy | sell
    entry: Mapped[str] = mapped_column(String(8), nullable=False)   # in | out | inout | out_by
    # Money and quantities are DECIMAL, never float.
    volume: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    price: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    profit: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False, default=Decimal("0"))
    mt5_commission: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False, default=Decimal("0"))
    swap: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False, default=Decimal("0"))
    executed_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)

    broker_account: Mapped["BrokerAccount"] = relationship()  # noqa: F821
    commission: Mapped[Optional["Commission"]] = relationship(  # noqa: F821
        back_populates="trade", uselist=False
    )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "broker_account_id": self.broker_account_id,
            "deal_ticket": self.deal_ticket,
            "order_ticket": self.order_ticket,
            "position_id": self.position_id,
            "symbol": self.symbol,
            "side": self.side,
            "entry": self.entry,
            "volume": str(self.volume),
            "price": str(self.price),
            "profit": str(self.profit),
            "mt5_commission": str(self.mt5_commission),
            "swap": str(self.swap),
            "executed_at": iso(self.executed_at),
        }
