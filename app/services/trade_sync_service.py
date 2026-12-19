"""Pull deals from MT5 into the trades table, without ever storing one twice.

How a sync avoids duplicates, in three layers:

1. The window overlaps the previous sync (SYNC_OVERLAP_MINUTES), so a deal that
   reached the terminal late is still picked up. Overlap means re-fetching deals
   we already have, which is fine because of 2 and 3.
2. Tickets already stored for the account are skipped before inserting.
3. The unique key (broker_account_id, deal_ticket) rejects anything that slips
   past 2, for example a second process syncing the same account at once.

`last_synced_at` only moves forward after the trades are committed, so a failed
sync is simply retried from the same point next time.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

from flask import current_app
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ..extensions import db
from ..models import BrokerAccount, Trade
from ..utils.crypto import SecretDecryptionError
from ..utils.errors import Conflict
from ..utils.timeutil import as_aware_utc, from_mt5_time, iso, utcnow
from .broker_account_service import credentials_for, get_broker_account
from .mt5.base import Deal, Mt5Client, Mt5Error, Mt5LoginFailed, Mt5Unavailable

log = logging.getLogger(__name__)

# One sync at a time per process: the worker and the manual API share it.
_sync_lock = threading.Lock()
_CHUNK = 500


@dataclass
class SyncResult:
    broker_account_id: int
    status: str                 # ok | login_failed | credentials_error | error
    fetched: int = 0
    inserted: int = 0
    skipped_existing: int = 0
    skipped_non_trade: int = 0
    error: str | None = None
    synced_until: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def _window(account: BrokerAccount, now: datetime) -> tuple[datetime, datetime]:
    cfg = current_app.config
    if account.last_synced_at:
        start = account.last_synced_at - timedelta(minutes=cfg["SYNC_OVERLAP_MINUTES"])
    else:
        start = now - timedelta(days=cfg["SYNC_INITIAL_LOOKBACK_DAYS"])
    # MT5 works on the broker server's clock. Widening the window by the offset
    # costs nothing, because duplicates are rejected anyway.
    slack = timedelta(hours=abs(cfg["MT5_SERVER_UTC_OFFSET_HOURS"]))
    return start - slack, now + slack


def _existing_tickets(account_id: int, tickets: list[int]) -> set[int]:
    found: set[int] = set()
    for i in range(0, len(tickets), _CHUNK):
        chunk = tickets[i:i + _CHUNK]
        found.update(db.session.scalars(
            select(Trade.deal_ticket).where(
                Trade.broker_account_id == account_id, Trade.deal_ticket.in_(chunk)
            )
        ))
    return found


def _to_trade(account_id: int, deal: Deal, offset_hours: int) -> Trade:
    return Trade(
        broker_account_id=account_id,
        deal_ticket=deal.ticket,
        order_ticket=deal.order,
        position_id=deal.position_id,
        symbol=deal.symbol,
        side=deal.side,
        entry=deal.entry_name,
        volume=deal.volume,
        price=deal.price,
        profit=deal.profit,
        mt5_commission=deal.commission,
        swap=deal.swap,
        executed_at=from_mt5_time(deal.time, offset_hours),
    )


def _record_failure(account: BrokerAccount, status: str, error: str) -> None:
    db.session.rollback()
    account.last_sync_status = status
    account.last_sync_error = error[:500]
    db.session.commit()


def sync_account(account: BrokerAccount, client: Mt5Client, *, now: datetime | None = None) -> SyncResult:
    """Sync one account. The caller must hold the sync lock.

    Raises Mt5Unavailable when the terminal is down (nothing else can sync either).
    Returns a result with status 'login_failed' or 'error' for per-account problems.
    """
    now = now or utcnow()
    date_from, date_to = _window(account, now)
    try:
        creds = credentials_for(account)
    except SecretDecryptionError as exc:
        # A configuration problem on our side, affecting this account only.
        _record_failure(account, "credentials_error", str(exc))
        return SyncResult(account.id, "credentials_error", error=str(exc))
    try:
        deals = client.fetch_deals(creds, as_aware_utc(date_from), as_aware_utc(date_to))
    except Mt5Unavailable as exc:
        _record_failure(account, "error", str(exc))
        raise
    except Mt5LoginFailed as exc:
        _record_failure(account, "login_failed", str(exc))
        return SyncResult(account.id, "login_failed", error=str(exc))
    except Mt5Error as exc:
        _record_failure(account, "error", str(exc))
        return SyncResult(account.id, "error", error=str(exc))

    trade_deals = {d.ticket: d for d in deals if d.side is not None}   # dict also de-dupes the batch
    result = SyncResult(account.id, "ok", fetched=len(deals),
                        skipped_non_trade=len(deals) - len(trade_deals))
    offset = current_app.config["MT5_SERVER_UTC_OFFSET_HOURS"]

    for attempt in (1, 2):
        existing = _existing_tickets(account.id, list(trade_deals))
        new = [_to_trade(account.id, d, offset) for t, d in trade_deals.items() if t not in existing]
        db.session.add_all(new)
        account.last_synced_at = now
        account.last_sync_status = "ok"
        account.last_sync_error = None
        try:
            db.session.commit()
        except IntegrityError:
            # Another process inserted some of these between our check and our
            # insert. Re-read what exists and try once more.
            db.session.rollback()
            if attempt == 2:
                raise
            continue
        result.inserted = len(new)
        result.skipped_existing = len(trade_deals) - len(new)
        break

    result.synced_until = iso(now)
    log.info("Synced account %s: %s", account.id, result.to_dict())
    return result


def sync_one(account_id: int, client: Mt5Client) -> SyncResult:
    account = get_broker_account(account_id)
    if not _sync_lock.acquire(timeout=1):
        raise Conflict("A trade sync is already running. Try again shortly.")
    try:
        return sync_account(account, client)
    finally:
        _sync_lock.release()


def sync_all(client: Mt5Client, *, wait: bool = True) -> list[SyncResult]:
    """Sync every active account, one at a time (an MT5 terminal holds one login)."""
    if not _sync_lock.acquire(timeout=-1 if wait else 1):
        raise Conflict("A trade sync is already running. Try again shortly.")
    try:
        accounts = db.session.scalars(
            select(BrokerAccount).where(BrokerAccount.is_active.is_(True)).order_by(BrokerAccount.id)
        ).all()
        results = []
        for account in accounts:
            results.append(sync_account(account, client))   # Mt5Unavailable stops the run
        return results
    finally:
        _sync_lock.release()
