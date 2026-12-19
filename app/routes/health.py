from __future__ import annotations

from flask import Blueprint, current_app, jsonify, send_from_directory
from sqlalchemy import text

from ..extensions import db
from ..services.mt5 import get_mt5_client

bp = Blueprint("health", __name__)


@bp.get("/")
def demo_page():
    """A small browser client for the WebSocket feed and commission events."""
    return send_from_directory(current_app.static_folder, "demo.html")


@bp.get("/api/health")
def health():
    try:
        db.session.execute(text("SELECT 1"))
        database = "ok"
    except Exception:  # noqa: BLE001
        db.session.rollback()
        database = "unavailable"
    mt5 = get_mt5_client().status()
    healthy = database == "ok" and mt5.get("connected", False)
    return jsonify({"status": "ok" if healthy else "degraded", "database": database, "mt5": mt5}), (
        200 if healthy else 503
    )
