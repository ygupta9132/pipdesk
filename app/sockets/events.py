"""Socket.IO event handlers.

Client -> server
    subscribe              {"symbols": ["EURUSD", "XAUUSD"]}
    unsubscribe            {"symbols": ["EURUSD"]}   (omit symbols to drop all)
    subscribe_commissions  {"user_id": 3}   or   {}  for every user's commissions
    subscribe_copier       {"copy_link_id": 2}   or   {}  for every copy link

Server -> client
    connected              {"sid": "..."}
    subscribed             {"symbols": [...]}        current subscriptions
    subscription_error     {"error": "..."}
    market_data            {"symbol", "bid", "ask", "spread", "time"}   every second
    market_data_error      {"symbol", "error"}       the terminal is unreachable
    commission_created     the commission, see Commission.to_dict()
    copier_update          {"action", "copy"}   the trade copier opened, closed... a copy
"""

from __future__ import annotations

from flask import current_app, request
from flask_socketio import emit, join_room, leave_room

from ..extensions import socketio
from ..live_data.market_feed import SubscriptionError, symbol_room
from ..services.mt5.base import Mt5Error
from .notifications import ALL_COMMISSIONS_ROOM, ALL_COPIER_ROOM, copy_link_room, user_room


def _feed():
    return current_app.extensions["market_feed"]


@socketio.on("connect")
def on_connect(auth=None):
    emit("connected", {"sid": request.sid})


@socketio.on("disconnect")
def on_disconnect(reason=None):
    _feed().remove_client(request.sid)


@socketio.on("subscribe")
def on_subscribe(data=None):
    feed = _feed()
    try:
        symbols = feed.validate((data or {}).get("symbols") if isinstance(data, dict) else data)
        unknown = [s for s in symbols if feed.snapshot(s) is None]
        if unknown:
            raise SubscriptionError(f"Unknown symbol(s): {', '.join(unknown)}")
        current = feed.subscribe(request.sid, symbols)
    except SubscriptionError as exc:
        emit("subscription_error", {"error": str(exc)})
        return
    except Mt5Error as exc:
        emit("subscription_error", {"error": f"Market data is unavailable: {exc}"})
        return
    for symbol in symbols:
        join_room(symbol_room(symbol))
    emit("subscribed", {"symbols": current})


@socketio.on("unsubscribe")
def on_unsubscribe(data=None):
    feed = _feed()
    requested = (data or {}).get("symbols") if isinstance(data, dict) else None
    before = feed.subscriptions(request.sid)
    try:
        to_drop = before if requested is None else feed.validate(requested)
    except SubscriptionError as exc:
        emit("subscription_error", {"error": str(exc)})
        return
    current = feed.unsubscribe(request.sid, to_drop)
    for symbol in to_drop:
        leave_room(symbol_room(symbol))
    emit("subscribed", {"symbols": current})


@socketio.on("subscribe_commissions")
def on_subscribe_commissions(data=None):
    user_id = (data or {}).get("user_id") if isinstance(data, dict) else None
    if user_id is None:
        join_room(ALL_COMMISSIONS_ROOM)
        emit("commissions_subscribed", {"scope": "all"})
        return
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
        emit("subscription_error", {"error": "user_id must be a positive integer."})
        return
    join_room(user_room(user_id))
    emit("commissions_subscribed", {"scope": "user", "user_id": user_id})


@socketio.on("subscribe_copier")
def on_subscribe_copier(data=None):
    link_id = (data or {}).get("copy_link_id") if isinstance(data, dict) else None
    if link_id is None:
        join_room(ALL_COPIER_ROOM)
        emit("copier_subscribed", {"scope": "all"})
        return
    if isinstance(link_id, bool) or not isinstance(link_id, int) or link_id <= 0:
        emit("subscription_error", {"error": "copy_link_id must be a positive integer."})
        return
    join_room(copy_link_room(link_id))
    emit("copier_subscribed", {"scope": "link", "copy_link_id": link_id})
