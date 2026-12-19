from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..extensions import db
from ..utils.timeutil import iso, utcnow


class BrokerAccount(db.Model):
    """An MT5 trading account belonging to a CRM user."""

    __tablename__ = "broker_accounts"
    __table_args__ = (
        # One MT5 account number is unique per trade server.
        UniqueConstraint("login", "server", name="uq_broker_accounts_login_server"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    login: Mapped[int] = mapped_column(BigInteger, nullable=False)
    server: Mapped[str] = mapped_column(String(120), nullable=False)
    # Encrypted with Fernet (utils/crypto.py). Never returned by the API.
    password_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    # Sync bookkeeping: where the next sync starts, and the last outcome.
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_sync_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    last_sync_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)

    user: Mapped["User"] = relationship(back_populates="broker_accounts")  # noqa: F821

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "user_id": self.user_id,
            "login": self.login,
            "server": self.server,
            "is_active": self.is_active,
            "last_synced_at": iso(self.last_synced_at),
            "last_sync_status": self.last_sync_status,
            "last_sync_error": self.last_sync_error,
            "created_at": iso(self.created_at),
        }
