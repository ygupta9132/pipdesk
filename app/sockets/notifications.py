"""Server-to-client notifications that are not market data."""

from __future__ import annotations

from ..extensions import socketio

# Rooms a client can join with the `subscribe_commissions` event.
ALL_COMMISSIONS_ROOM = "commissions"
# Rooms a client can join with the `subscribe_copier` event.
ALL_COPIER_ROOM = "copier"


def user_room(user_id: int) -> str:
    return f"user:{user_id}"


def copy_link_room(copy_link_id: int) -> str:
    return f"copier:{copy_link_id}"


def notify_commission_created(commission) -> None:
    """Emit `commission_created` to the trade owner's room and to the all-commissions room.

    Called only after the commission is committed.
    """
    payload = commission.to_dict()
    socketio.emit("commission_created", payload, to=user_room(payload["user_id"]))
    socketio.emit("commission_created", payload, to=ALL_COMMISSIONS_ROOM)


def notify_copier_update(action: str, copied_position) -> None:
    """Emit `copier_update` when the copier opens, closes, adopts, skips or fails a copy.

    `action` is one of: opened, partially_closed, closed, adopted, skipped, failed,
    close_failed.
    Called only after the change is committed.
    """
    payload = {"action": action, "copy": copied_position.to_dict()}
    socketio.emit("copier_update", payload, to=copy_link_room(copied_position.copy_link_id))
    socketio.emit("copier_update", payload, to=ALL_COPIER_ROOM)
