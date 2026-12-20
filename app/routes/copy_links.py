from __future__ import annotations

from flask import Blueprint, jsonify, url_for

from ..services import copy_link_service, trade_copier
from ..services.mt5 import get_mt5_client
from ..utils.errors import ApiError
from ..utils.validation import (
    CopiedPositionQuery,
    CopyLinkCreate,
    CopyLinkQuery,
    CopyLinkUpdate,
    paginated,
    parse_json,
    parse_query,
)

bp = Blueprint("copy_links", __name__, url_prefix="/api/copy-links")


@bp.post("")
def create_copy_link():
    """Start copying one account's trades onto another."""
    link = copy_link_service.create_link(parse_json(CopyLinkCreate))
    response = jsonify(link.to_dict())
    response.status_code = 201
    response.headers["Location"] = url_for("copy_links.get_copy_link", link_id=link.id)
    return response


@bp.get("")
def list_copy_links():
    query = parse_query(CopyLinkQuery)
    links, total = copy_link_service.list_links(query)
    return jsonify(paginated([link.to_dict() for link in links], total, query))


@bp.get("/<int:link_id>")
def get_copy_link(link_id: int):
    return jsonify(copy_link_service.get_link(link_id).to_dict())


@bp.patch("/<int:link_id>")
def update_copy_link(link_id: int):
    """Pause or resume ({"is_active": false}), or change the multiplier for new copies."""
    return jsonify(copy_link_service.update_link(link_id, parse_json(CopyLinkUpdate)).to_dict())


@bp.post("/<int:link_id>/run")
def run_copy_link(link_id: int):
    """Run the copier for this link now, instead of waiting for the worker."""
    result = trade_copier.run_one(link_id, get_mt5_client())
    if result.status in ("master_login_failed", "slave_login_failed"):
        raise ApiError(result.error or "MT5 login failed", status=502, code="mt5_login_failed")
    if result.status == "credentials_error":
        raise ApiError(result.error or "Stored credentials are unreadable", status=500,
                       code="credentials_unreadable")
    if result.status == "error":
        raise ApiError(result.error or "MT5 request failed", status=502, code="mt5_error")
    return jsonify(result.to_dict())


@bp.get("/<int:link_id>/positions")
def list_copied_positions(link_id: int):
    """What the copier did for this link: one row per master position."""
    query = parse_query(CopiedPositionQuery)
    rows, total = copy_link_service.list_copied_positions(link_id, query)
    return jsonify(paginated([row.to_dict() for row in rows], total, query))
