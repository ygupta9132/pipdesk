from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Numeric, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..extensions import db
from ..utils.timeutil import iso, utcnow


class CopyLink(db.Model):
    """The trade copier's configuration: copy MASTER's trades onto SLAVE.

    One master can have many slaves, and one slave can follow several masters.
    An account cannot be both a master and a slave (checked by the service), so
    chains (A to B to C) and loops (A to B to A) cannot be built.
    """

    __tablename__ = "copy_links"
    __table_args__ = (
        UniqueConstraint("master_account_id", "slave_account_id", name="uq_copy_links_pair"),
        CheckConstraint("master_account_id <> slave_account_id", name="ck_copy_links_not_self"),
        CheckConstraint("volume_multiplier > 0", name="ck_copy_links_multiplier_positive"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    master_account_id: Mapped[int] = mapped_column(
        ForeignKey("broker_accounts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    slave_account_id: Mapped[int] = mapped_column(
        ForeignKey("broker_accounts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Slave volume = master volume x multiplier, rounded down to the symbol's lot step.
    volume_multiplier: Mapped[Decimal] = mapped_column(Numeric(8, 2), nullable=False, default=Decimal("1"))
    # False = paused: no new copies, but existing copies still follow the master's closes.
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    # Set on the first run. Master positions already open then are not copied.
    copying_since: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_run_status: Mapped[str | None] = mapped_column(String(30), nullable=True)
    last_run_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)

    master_account: Mapped["BrokerAccount"] = relationship(foreign_keys=[master_account_id])  # noqa: F821
    slave_account: Mapped["BrokerAccount"] = relationship(foreign_keys=[slave_account_id])  # noqa: F821

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "master_account_id": self.master_account_id,
            "slave_account_id": self.slave_account_id,
            "volume_multiplier": str(self.volume_multiplier),
            "is_active": self.is_active,
            "copying_since": iso(self.copying_since),
            "last_run_at": iso(self.last_run_at),
            "last_run_status": self.last_run_status,
            "last_run_error": self.last_run_error,
            "created_at": iso(self.created_at),
        }
