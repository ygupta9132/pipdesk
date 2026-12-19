from __future__ import annotations

from flask import Blueprint, jsonify
from sqlalchemy import func, select

from ..extensions import db
from ..models import Trade
from ..services import trade_sync_service
from ..services.broker_account_service import get_broker_account
from ..services.mt5 import get_mt5_client
from ..utils.validation import TradeQuery, paginated, parse_query

bp = Blueprint("trades", __name__, url_prefix="/api/trades")


@bp.get("")
def list_trades():
    query = parse_query(TradeQuery)
    stmt = select(Trade)
    if query.broker_account_id is not None:
        get_broker_account(query.broker_account_id)  # 404 for an unknown account
        stmt = stmt.where(Trade.broker_account_id == query.broker_account_id)
    if query.symbol is not None:
        stmt = stmt.where(Trade.symbol == query.symbol)
    total = db.session.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.session.scalars(
        stmt.order_by(Trade.executed_at.desc(), Trade.id.desc()).limit(query.limit).offset(query.offset)
    ).all()
    return jsonify(paginated([t.to_dict() for t in rows], total, query))


@bp.post("/sync")
def sync_all_trades():
    """Sync every active account now. A per-account failure is reported, not fatal."""
    results = trade_sync_service.sync_all(get_mt5_client(), wait=False)
    return jsonify({
        "accounts": len(results),
        "trades_inserted": sum(r.inserted for r in results),
        "results": [r.to_dict() for r in results],
    })
