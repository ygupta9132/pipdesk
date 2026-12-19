"""Time helpers. The database stores naive datetimes that are always UTC."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def as_aware_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return as_aware_utc(value).isoformat().replace("+00:00", "Z")


def from_mt5_time(seconds: int, server_utc_offset_hours: int = 0) -> datetime:
    """MT5 reports deal times on the broker server's clock. Convert to UTC."""
    server_time = datetime.fromtimestamp(seconds, tz=timezone.utc).replace(tzinfo=None)
    return server_time - timedelta(hours=server_utc_offset_hours)
