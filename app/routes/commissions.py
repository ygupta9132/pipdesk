from __future__ import annotations

from decimal import Decimal

from flask import Blueprint, current_app, jsonify

from ..services import commission_service
from ..services.broker_account_service import get_broker_account
from ..utils.validation import CommissionCalculate, CommissionQuery, paginated, parse_json, parse_query

bp = Blueprint("commissions", __name__, url_prefix="/api/commissions")


@bp.post("/calculate")
def calculate():
    """Charge every trade that has no commission yet. Safe to call repeatedly."""
    body = parse_json(CommissionCalculate, required=False)
    if body.broker_account_id is not None:
        get_broker_account(body.broker_account_id)
    created = commission_service.calculate_commissions(broker_account_id=body.broker_account_id)
    total = sum((c.amount for c in created), Decimal("0"))
    return jsonify({
        "created": len(created),
        "total_amount": str(total.quantize(Decimal("0.01"))),
        "rate_per_lot": str(current_app.config["COMMISSION_PER_LOT"]),
        "basis": current_app.config["COMMISSION_BASIS"],
        "commissions": [c.to_dict() for c in created],
    })


@bp.get("")
def list_commissions():
    query = parse_query(CommissionQuery)
    rows, total = commission_service.list_commissions(query)
    return jsonify(paginated([c.to_dict() for c in rows], total, query))
