from __future__ import annotations

from flask import Blueprint, jsonify, url_for

from ..services import broker_account_service, commission_service, user_service
from ..utils.validation import BrokerAccountCreate, Pagination, UserCreate, paginated, parse_json, parse_query

bp = Blueprint("users", __name__, url_prefix="/api/users")


@bp.post("")
def create_user():
    user = user_service.create_user(parse_json(UserCreate))
    response = jsonify(user.to_dict())
    response.status_code = 201
    response.headers["Location"] = url_for("users.get_user", user_id=user.id)
    return response


@bp.get("")
def list_users():
    page = parse_query(Pagination)
    users, total = user_service.list_users(page)
    return jsonify(paginated([u.to_dict() for u in users], total, page))


@bp.get("/<int:user_id>")
def get_user(user_id: int):
    return jsonify(user_service.get_user(user_id).to_dict(with_accounts=True))


@bp.post("/<int:user_id>/broker-accounts")
def add_broker_account(user_id: int):
    account = broker_account_service.add_broker_account(user_id, parse_json(BrokerAccountCreate))
    response = jsonify(account.to_dict())
    response.status_code = 201
    response.headers["Location"] = url_for("broker_accounts.get_broker_account", account_id=account.id)
    return response


@bp.get("/<int:user_id>/broker-accounts")
def list_broker_accounts(user_id: int):
    accounts = broker_account_service.list_broker_accounts(user_id)
    return jsonify({"items": [a.to_dict() for a in accounts], "total": len(accounts)})


@bp.get("/<int:user_id>/commissions/summary")
def commission_summary(user_id: int):
    return jsonify(commission_service.user_commission_summary(user_id))
