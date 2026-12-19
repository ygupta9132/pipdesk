from __future__ import annotations

from flask import Blueprint, current_app, jsonify

from ..services import broker_account_service, trade_sync_service
from ..services.mt5 import get_mt5_client
from ..utils.crypto import SecretDecryptionError
from ..utils.errors import ApiError

bp = Blueprint("broker_accounts", __name__, url_prefix="/api/broker-accounts")


@bp.get("/<int:account_id>")
def get_broker_account(account_id: int):
    return jsonify(broker_account_service.get_broker_account(account_id).to_dict())


@bp.get("/<int:account_id>/positions")
def list_open_positions(account_id: int):
    """The account's open positions, read live from MT5 (not stored)."""
    account = broker_account_service.get_broker_account(account_id)
    try:
        creds = broker_account_service.credentials_for(account)
    except SecretDecryptionError as exc:
        raise ApiError(str(exc), status=500, code="credentials_unreadable") from exc
    positions = get_mt5_client().get_positions(creds)    # MT5 errors map to 502/503
    offset = current_app.config["MT5_SERVER_UTC_OFFSET_HOURS"]
    items = [p.to_dict(offset) for p in sorted(positions, key=lambda p: p.ticket)]
    return jsonify({"broker_account_id": account_id, "items": items, "total": len(items)})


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
