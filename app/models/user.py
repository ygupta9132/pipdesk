from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..extensions import db
from ..utils.timeutil import iso, utcnow


class User(db.Model):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    email: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)

    broker_accounts: Mapped[list["BrokerAccount"]] = relationship(  # noqa: F821
        back_populates="user", cascade="all, delete-orphan", order_by="BrokerAccount.id"
    )

    def to_dict(self, *, with_accounts: bool = False) -> dict:
        data = {
            "id": self.id,
            "name": self.name,
            "email": self.email,
            "created_at": iso(self.created_at),
        }
        if with_accounts:
            data["broker_accounts"] = [account.to_dict() for account in self.broker_accounts]
        return data
