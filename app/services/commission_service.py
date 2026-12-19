"""The commission engine: $5 (COMMISSION_PER_LOT) per lot traded.

Idempotent by design. It only looks at trades that have no commission yet, and
the unique key on commissions.trade_id makes a second charge for the same trade
impossible even if two workers run at once. Run it as often as you like.

Assumption (documented in the README): with COMMISSION_BASIS=per_deal, every buy
or sell deal is charged, so opening and closing one lot counts as two lots
traded. COMMISSION_BASIS=opening_only charges only opening deals, which is one
charge per round trip.
"""

from __future__ import annotations

import logging
from decimal import ROUND_HALF_UP, Decimal

from flask import current_app
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from ..extensions import db
from ..models import BrokerAccount, Commission, Trade
from ..sockets.notifications import notify_commission_created
from ..utils.validation import CommissionQuery
from .user_service import get_user

log = logging.getLogger(__name__)
CENT = Decimal("0.01")


def commission_amount(lots: Decimal, rate_per_lot: Decimal) -> Decimal:
    return (Decimal(lots) * Decimal(rate_per_lot)).quantize(CENT, rounding=ROUND_HALF_UP)


def calculate_commissions(*, broker_account_id: int | None = None) -> list[Commission]:
    cfg = current_app.config
    rate = Decimal(cfg["COMMISSION_PER_LOT"])

    query = (
        select(Trade)
        .outerjoin(Commission, Commission.trade_id == Trade.id)
        .where(Commission.id.is_(None))
        .order_by(Trade.id)
    )
    if cfg["COMMISSION_BASIS"] == "opening_only":
        query = query.where(Trade.entry == "in")
    if broker_account_id is not None:
        query = query.where(Trade.broker_account_id == broker_account_id)

    for attempt in (1, 2):
        trades = db.session.scalars(query).all()
        created = [
            Commission(
                trade_id=trade.id,
                broker_account_id=trade.broker_account_id,
                lots=trade.volume,
                rate_per_lot=rate,
                amount=commission_amount(trade.volume, rate),
            )
            for trade in trades
        ]
        if not created:
            return []
        db.session.add_all(created)
        try:
            db.session.commit()
        except IntegrityError:
            # A concurrent run charged some of these first. Recompute what is left.
            db.session.rollback()
            if attempt == 2:
                raise
            continue
        break

    # Announce only after the commit, so a listener never hears about a
    # commission that was then rolled back.
    for commission in created:
        notify_commission_created(commission)
    log.info("Created %d commission(s)", len(created))
    return created


def list_commissions(query: CommissionQuery) -> tuple[list[Commission], int]:
    stmt = select(Commission).join(BrokerAccount, Commission.broker_account_id == BrokerAccount.id)
    if query.user_id is not None:
        stmt = stmt.where(BrokerAccount.user_id == query.user_id)
    if query.broker_account_id is not None:
        stmt = stmt.where(Commission.broker_account_id == query.broker_account_id)
    total = db.session.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.session.scalars(
        stmt.options(joinedload(Commission.trade), joinedload(Commission.broker_account))
        .order_by(Commission.id.desc()).limit(query.limit).offset(query.offset)
    ).all()
    return list(rows), total


def user_commission_summary(user_id: int) -> dict:
    get_user(user_id)
    row = db.session.execute(
        select(func.count(Commission.id), func.coalesce(func.sum(Commission.lots), 0),
               func.coalesce(func.sum(Commission.amount), 0))
        .join(BrokerAccount, Commission.broker_account_id == BrokerAccount.id)
        .where(BrokerAccount.user_id == user_id)
    ).one()
    count, lots, amount = row
    return {
        "user_id": user_id,
        "commission_count": int(count),
        "total_lots": str(Decimal(str(lots)).quantize(CENT)),
        "total_amount": str(Decimal(str(amount)).quantize(CENT)),
        "currency": "USD",
    }
