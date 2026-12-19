from __future__ import annotations

from flask import Blueprint, jsonify

from ..services import broker_account_service, trade_sync_service
from ..services.mt5 import get_mt5_client
from ..utils.errors import ApiError

bp = Blueprint("broker_accounts", __name__, url_prefix="/api/broker-accounts")


@bp.get("/<int:account_id>")
def get_broker_account(account_id: int):
    return jsonify(broker_account_service.get_broker_account(account_id).to_dict())


@bp.post("/<int:account_id>/sync")
def sync_broker_account(account_id: int):
    """Sync one account's trades from MT5 now, instead of waiting for the worker."""
    result = trade_sync_service.sync_one(account_id, get_mt5_client())
    if result.status == "login_failed":
        raise ApiError(result.error or "MT5 login failed", status=502, code="mt5_login_failed")
    if result.status == "credentials_error":
        # Our key cannot read the stored password: a server-side problem, not the caller's.
        raise ApiError(result.error or "Stored credentials are unreadable", status=500,
                       code="credentials_unreadable")
    if result.status == "error":
        raise ApiError(result.error or "MT5 sync failed", status=502, code="mt5_error")
    return jsonify(result.to_dict())
