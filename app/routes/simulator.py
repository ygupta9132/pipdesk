"""Trade by hand on the simulated terminal. Registered only when MT5_MODE=mock.

These endpoints stand in for a trader clicking Buy or Sell in MetaTrader, so the
trade copier can be shown end to end without a terminal. In live mode they do
not exist: the CRM only places orders as copies of a master account's trades.
"""

from __future__ import annotations

from flask import Blueprint, current_app, jsonify

from ..services.broker_account_service import get_broker_account
from ..services.mt5 import get_mt5_client
from ..services.mt5.base import Mt5OrderRejected, format_lots
from ..utils.errors import ApiError, NotFound
from ..utils.validation import SimulatedClose, SimulatedOrder, parse_json

bp = Blueprint("simulator", __name__, url_prefix="/api/simulator")


def _offset() -> int:
    return current_app.config["MT5_SERVER_UTC_OFFSET_HOURS"]


def _rejected(exc: Mt5OrderRejected) -> ApiError:
    return ApiError(str(exc), status=422, code="order_rejected")


@bp.post("/accounts/<int:account_id>/positions")
def open_position(account_id: int):
    """Open a position on the account, as its trader would: {symbol, side, volume}."""
    account = get_broker_account(account_id)
    order = parse_json(SimulatedOrder)
    try:
        position = get_mt5_client().place(account.login, symbol=order.symbol, side=order.side,
                                          volume=str(order.volume))
    except Mt5OrderRejected as exc:
        raise _rejected(exc) from exc
    return jsonify(position.to_dict(_offset())), 201


@bp.post("/accounts/<int:account_id>/positions/<int:ticket>/close")
def close_position(account_id: int, ticket: int):
    """Close a position, or part of it with {"volume": 0.5}."""
    account = get_broker_account(account_id)
    body = parse_json(SimulatedClose, required=False)
    client = get_mt5_client()
    if not any(p.ticket == ticket for p in client.positions(account.login)):
        raise NotFound(f"Position {ticket} is not open on account {account_id}.")
    try:
        client.close(account.login, ticket, str(body.volume) if body.volume is not None else None)
    except Mt5OrderRejected as exc:
        raise _rejected(exc) from exc
    remaining = next((p for p in client.positions(account.login) if p.ticket == ticket), None)
    return jsonify({"ticket": ticket, "closed": remaining is None,
                    "remaining_volume": format_lots(remaining.volume if remaining else 0)})
