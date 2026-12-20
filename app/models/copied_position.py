from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, Integer, Numeric, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..extensions import db
from ..utils.timeutil import iso, utcnow

# pending: claimed, the copy order is being sent (or was interrupted)
# open:    the copy is open on the slave
# closed:  the copy was closed (see reason)
# skipped: deliberately not copied (see reason)
# failed:  the slave's server refused the order (see error); retried a few times
STATUSES = ("pending", "open", "closed", "skipped", "failed")
LIVE_STATUSES = ("pending", "open")


class CopiedPosition(db.Model):
    """One master position and its copy on one slave: the copier's memory."""

    __tablename__ = "copied_positions"
    __table_args__ = (
        # The "never copy twice" guard: a master position gets one row per link,
        # ever, and the row is committed before the copy order is sent.
        UniqueConstraint("copy_link_id", "master_position_id", name="uq_copied_positions_link_master"),
        Index("ix_copied_positions_link_status", "copy_link_id", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    copy_link_id: Mapped[int] = mapped_column(
        ForeignKey("copy_links.id", ondelete="CASCADE"), nullable=False
    )
    master_position_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    slave_position_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    side: Mapped[str] = mapped_column(String(4), nullable=False)
    # The master's volume last mirrored (None for a copy found on the slave with no record).
    master_volume: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    # The copy's volume: what is open now, or what was open when it closed.
    slave_volume: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    # Stored per copy, so changing the link's multiplier only affects new copies.
    multiplier: Mapped[Decimal | None] = mapped_column(Numeric(8, 2), nullable=True)
    open_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 6), nullable=True)
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(40), nullable=True)
    error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    opened_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    copy_link: Mapped["CopyLink"] = relationship()  # noqa: F821

    def to_dict(self) -> dict:
        def text(value):
            return str(value) if value is not None else None

        return {
            "id": self.id,
            "copy_link_id": self.copy_link_id,
            "master_position_id": self.master_position_id,
            "slave_position_id": self.slave_position_id,
            "symbol": self.symbol,
            "side": self.side,
            "master_volume": text(self.master_volume),
            "slave_volume": text(self.slave_volume),
            "multiplier": text(self.multiplier),
            "open_price": text(self.open_price),
            "status": self.status,
            "reason": self.reason,
            "error": self.error,
            "attempts": self.attempts,
            "opened_at": iso(self.opened_at),
            "closed_at": iso(self.closed_at),
            "updated_at": iso(self.updated_at),
        }
