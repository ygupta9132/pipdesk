"""Server-to-client notifications that are not market data."""

from __future__ import annotations

from ..extensions import socketio

# Rooms a client can join with the `subscribe_commissions` event.
ALL_COMMISSIONS_ROOM = "commissions"


def user_room(user_id: int) -> str:
    return f"user:{user_id}"


def notify_commission_created(commission) -> None:
    """Emit `commission_created` to the trade owner's room and to the all-commissions room.

    Called only after the commission is committed.
    """
    payload = commission.to_dict()
    socketio.emit("commission_created", payload, to=user_room(payload["user_id"]))
    socketio.emit("commission_created", payload, to=ALL_COMMISSIONS_ROOM)
