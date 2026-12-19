"""The master-slave trade copier.

Each run compares the master's open positions with their copies on the slave and
fixes the difference:

    the master opened a position      ->  open a copy (master volume x multiplier)
    the master closed part of one     ->  close the same share of the copy
    the master closed one             ->  close the copy

Comparing states, instead of replaying events, makes a run idempotent: a second
run in a row changes nothing. It also lets the copier catch up by itself after
downtime, because whatever it missed is just more difference to fix.

How a position is never copied twice:

1. copied_positions has a unique key (copy_link_id, master_position_id), and
   the row is committed as "pending" BEFORE the order is sent: claim, then act.
2. Every copy order carries the copier's magic number and a tag in its comment,
   "cp<link>:<master position>". If the process dies after sending an order but
   before saving the result, the next run finds the tagged position on the slave
   and adopts it, instead of opening a second one.
3. Master positions carrying the copier's magic number are never copied, so a
   copy is never copied again.

Safety rules. Positions already open on the master when a link first runs are
not copied, and neither are positions older than COPIER_MAX_DELAY_SECONDS: the
copier follows new trades, it does not jump into running ones at a worse price.
Closes run before opens, so exposure goes down before it goes up. A copy that
disappears from the slave (closed by hand, stopped out) is not reopened.
"""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import ROUND_DOWN, Decimal

from flask import current_app
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError

from ..extensions import db
from ..models import CopiedPosition, CopyLink
from ..models.copied_position import LIVE_STATUSES
from ..sockets.notifications import notify_copier_update
from ..utils.crypto import SecretDecryptionError
from ..utils.errors import Conflict
from ..utils.timeutil import from_mt5_time, utcnow
from .broker_account_service import credentials_for
from .copy_link_service import get_link
from .mt5.base import Mt5Client, Mt5Error, Mt5LoginFailed, Mt5Unavailable, Position, SymbolSpec

log = logging.getLogger(__name__)

# One copier run at a time per process: the worker and the manual API share it.
_copier_lock = threading.Lock()
TAG_PATTERN = re.compile(r"^cp(\d+):(\d+)$")


def copy_tag(link_id: int, master_ticket: int) -> str:
    """The comment on a copy order. Short enough for MT5's 31-character comment limit."""
    return f"cp{link_id}:{master_ticket}"


def parse_tag(comment: str | None, link_id: int) -> int | None:
    """The master position a slave position copies, if its tag belongs to this link."""
    match = TAG_PATTERN.match((comment or "").strip())
    if match and int(match.group(1)) == link_id:
        return int(match.group(2))
    return None


def copy_volume(master_volume: Decimal, multiplier: Decimal, spec: SymbolSpec) -> Decimal:
    """Master volume x multiplier, rounded DOWN to the symbol's lot step.

    Rounding down means a copy never carries more risk than the multiplier says.
    Returns 0 when the result is below the symbol's minimum volume.
    """
    raw = Decimal(master_volume) * Decimal(multiplier)
    steps = (raw / spec.volume_step).to_integral_value(rounding=ROUND_DOWN)
    volume = min(steps * spec.volume_step, spec.volume_max)
    return volume if volume >= spec.volume_min else Decimal("0")


@dataclass
class CopyResult:
    copy_link_id: int
    status: str = "ok"     # ok | credentials_error | master_login_failed | slave_login_failed | error
    opened: int = 0
    closed: int = 0
    partially_closed: int = 0
    adopted: int = 0
    skipped: int = 0
    failed: int = 0
    error: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


class _LinkRun:
    """One reconciliation of one copy link."""

    def __init__(self, link: CopyLink, client: Mt5Client, now: datetime):
        cfg = current_app.config
        self.link = link
        self.client = client
        self.now = now
        self.magic = cfg["COPIER_MAGIC"]
        self.max_delay = cfg["COPIER_MAX_DELAY_SECONDS"]
        self.max_attempts = cfg["COPIER_MAX_ATTEMPTS"]
        self.offset = cfg["MT5_SERVER_UTC_OFFSET_HOURS"]
        self.result = CopyResult(link.id)
        self.slave_creds = None
        self.slaves: dict[int, Position] = {}
        self._specs: dict[str, SymbolSpec | None] = {}

    # ------------------------------------------------------------------ the run

    def run(self) -> CopyResult:
        link = self.link
        try:
            master_creds = credentials_for(link.master_account)
            self.slave_creds = credentials_for(link.slave_account)
        except SecretDecryptionError as exc:
            return self._fail("credentials_error", exc)

        master_positions = self._read(master_creds, "master")
        if master_positions is None:
            return self.result
        slave_positions = self._read(self.slave_creds, "slave")
        if slave_positions is None:
            return self.result

        masters = {p.ticket: p for p in master_positions if p.magic != self.magic}
        self.slaves = {p.ticket: p for p in slave_positions}
        tagged: dict[int, Position] = {}
        for position in slave_positions:
            if position.magic == self.magic:
                master_ticket = parse_tag(position.comment, link.id)
                if master_ticket is not None:
                    tagged[master_ticket] = position
        rows = self._load_rows(set(masters) | set(tagged))

        if link.copying_since is None:
            self._take_baseline(masters, rows)

        try:
            # Closes first, so exposure goes down before it goes up.
            for ticket in sorted((set(rows) | set(tagged)) - set(masters)):
                self._guarded(self._master_closed, ticket, rows.get(ticket), tagged.get(ticket))
            for ticket in sorted(masters):
                self._guarded(self._master_open, masters[ticket], rows.get(ticket), tagged.get(ticket))
        except Mt5Unavailable as exc:
            self._record("error", exc)
            raise

        link.last_run_at = self.now
        link.last_run_status = "ok"
        link.last_run_error = self.result.error
        db.session.commit()
        return self.result

    def _read(self, creds, role: str) -> list[Position] | None:
        try:
            return self.client.get_positions(creds)
        except Mt5Unavailable as exc:
            self._record("error", exc)
            raise
        except Mt5LoginFailed as exc:
            self._fail(f"{role}_login_failed", exc)
        except Mt5Error as exc:
            self._fail("error", exc)
        return None

    def _guarded(self, step, *args) -> None:
        """Run one position's step. An MT5 error affects that position only."""
        try:
            step(*args)
        except Mt5Unavailable:
            raise
        except Mt5Error as exc:
            db.session.rollback()
            self.result.failed += 1
            self.result.error = str(exc)[:500]
            log.warning("Copy link %s: %s", self.link.id, exc)

    def _load_rows(self, tickets: set[int]) -> dict[int, CopiedPosition]:
        rows = db.session.scalars(
            select(CopiedPosition).where(
                CopiedPosition.copy_link_id == self.link.id,
                or_(CopiedPosition.status.in_(LIVE_STATUSES),
                    CopiedPosition.master_position_id.in_(tickets)),
            )
        ).all()
        return {row.master_position_id: row for row in rows}

    def _take_baseline(self, masters: dict[int, Position], rows: dict[int, CopiedPosition]) -> None:
        """First run: record the master's open positions as not to be copied."""
        for ticket, master in masters.items():
            if ticket not in rows:
                row = self._new_row(ticket, master.symbol, master.side, master.volume)
                row.status, row.reason = "skipped", "opened_before_link"
                rows[ticket] = row
                self.result.skipped += 1
        self.link.copying_since = self.now
        db.session.commit()

    # ------------------------------------------------------------------ per position

    def _find_copy(self, row: CopiedPosition | None, tagged: Position | None) -> Position | None:
        """The copy on the slave: by the ticket we saved, else by its tag."""
        if row is not None and row.slave_position_id in self.slaves:
            return self.slaves[row.slave_position_id]
        return tagged

    def _master_closed(self, ticket: int, row: CopiedPosition | None, tagged: Position | None) -> None:
        copy = self._find_copy(row, tagged)
        if copy is None:
            if row is not None and row.status == "open":
                self._finish(row, "closed", "closed_on_slave")
            elif row is not None and row.status == "pending":
                self._finish(row, "skipped", "master_closed_before_copy")
            return
        if row is None or row.status != "open" or row.slave_position_id != copy.ticket:
            row = self._adopt(ticket, row, copy, master=None)
            if row is None:
                return
        self._close(row, copy, copy.volume, reason="master_closed")

    def _master_open(self, master: Position, row: CopiedPosition | None, tagged: Position | None) -> None:
        copy = self._find_copy(row, tagged)
        if copy is not None:
            if row is None or row.status != "open" or row.slave_position_id != copy.ticket:
                row = self._adopt(master.ticket, row, copy, master=master)
                if row is None:
                    return
            self._follow_volume(row, master, copy)
            return

        if row is not None:
            if row.status == "open":
                # The copy is gone while the master is still open: closed by hand on
                # the slave, or stopped out. Respect that; never reopen it.
                self._finish(row, "closed", "closed_on_slave")
                return
            if row.status in ("closed", "skipped"):
                return
            if row.attempts >= self.max_attempts:
                if row.status == "pending":
                    row.status, row.error = "failed", row.error or "Gave up after repeated attempts"
                    self._commit()
                return
            # pending (interrupted) or failed with attempts left: try again below

        if not self.link.is_active:
            return      # paused: no new copies
        opened_at = from_mt5_time(master.time, self.offset)
        if (self.now - opened_at).total_seconds() > self.max_delay:
            self._skip(master, row, "too_old")
            return
        spec = self._spec(master.symbol)
        if spec is None:
            self._skip(master, row, "unknown_symbol")
            return
        volume = copy_volume(master.volume, self.link.volume_multiplier, spec)
        if volume == 0:
            self._skip(master, row, "volume_below_minimum")
            return
        self._open(master, row, volume)

    def _follow_volume(self, row: CopiedPosition, master: Position, copy: Position) -> None:
        """Mirror a partial close. (Netting accounts can also add to a position;
        copies follow reductions only.)"""
        if row.master_volume is not None and master.volume >= row.master_volume:
            if master.volume > row.master_volume:
                row.master_volume = master.volume
                self._commit()
            return
        spec = self._spec(copy.symbol)
        multiplier = row.multiplier or self.link.volume_multiplier
        target = copy_volume(master.volume, multiplier, spec) if spec else Decimal("0")
        excess = copy.volume - target
        if row.master_volume is None or excess <= 0:
            row.master_volume = master.volume
            self._commit()
            return
        if target == 0:
            self._close(row, copy, copy.volume, reason="master_reduced", master_volume=master.volume)
        elif excess >= spec.volume_min:
            self._close(row, copy, excess, reason=None, master_volume=master.volume)
        else:
            # Too small to close on its own; a further reduction will include it,
            # because the target is computed from the master's whole volume.
            row.master_volume = master.volume
            self._commit()

    # ------------------------------------------------------------------ actions

    def _open(self, master: Position, row: CopiedPosition | None, volume: Decimal) -> None:
        if row is None:
            row = self._new_row(master.ticket, master.symbol, master.side, master.volume)
        row.status, row.reason, row.error = "pending", None, None
        row.master_volume = master.volume
        row.multiplier = self.link.volume_multiplier
        row.attempts += 1
        if not self._commit():
            return          # another process claimed this position first
        try:
            order = self.client.open_position(
                self.slave_creds, symbol=master.symbol, side=master.side, volume=volume,
                magic=self.magic, comment=copy_tag(self.link.id, master.ticket),
            )
        except Mt5Unavailable:
            raise           # the row stays pending; the next run adopts or retries it
        except Mt5Error as exc:
            row.status, row.error = "failed", str(exc)[:500]
            self._commit()
            self.result.failed += 1
            self.result.error = row.error
            notify_copier_update("failed", row)
            return
        row.status = "open"
        row.slave_position_id = order.order
        row.slave_volume = order.volume or volume
        row.open_price = order.price
        row.opened_at = self.now
        self._commit()
        self.result.opened += 1
        notify_copier_update("opened", row)

    def _close(self, row: CopiedPosition, copy: Position, volume: Decimal, *, reason: str | None,
               master_volume: Decimal | None = None) -> None:
        try:
            self.client.close_position(self.slave_creds, copy, volume, magic=self.magic,
                                       comment=copy_tag(self.link.id, row.master_position_id))
        except Mt5Unavailable:
            raise
        except Mt5Error as exc:
            row.error = str(exc)[:500]
            self._commit()
            self.result.failed += 1
            self.result.error = row.error
            notify_copier_update("close_failed", row)
            return
        row.error = None
        if master_volume is not None:
            row.master_volume = master_volume
        if volume >= copy.volume:
            row.status, row.reason, row.closed_at = "closed", reason, self.now
            row.slave_volume = copy.volume
            action = "closed"
            self.result.closed += 1
        else:
            row.slave_volume = copy.volume - volume
            action = "partially_closed"
            self.result.partially_closed += 1
        self._commit()
        notify_copier_update(action, row)

    def _adopt(self, ticket: int, row: CopiedPosition | None, copy: Position,
               master: Position | None) -> CopiedPosition | None:
        """Take over a copy found on the slave by its tag, for example one whose order
        was sent just before a crash. Without this it would be opened a second time."""
        if row is None:
            row = self._new_row(ticket, copy.symbol, copy.side, master.volume if master else None)
        row.status, row.reason, row.error = "open", None, None
        row.slave_position_id = copy.ticket
        row.slave_volume = copy.volume
        row.open_price = row.open_price or copy.price_open
        row.opened_at = row.opened_at or from_mt5_time(copy.time, self.offset)
        if row.master_volume is None and master is not None:
            row.master_volume = master.volume
        if row.multiplier is None:
            row.multiplier = self.link.volume_multiplier
        if not self._commit():
            return None
        self.result.adopted += 1
        notify_copier_update("adopted", row)
        return row

    def _skip(self, master: Position, row: CopiedPosition | None, reason: str) -> None:
        if row is None:
            row = self._new_row(master.ticket, master.symbol, master.side, master.volume)
        row.status, row.reason = "skipped", reason
        if not self._commit():
            return
        self.result.skipped += 1
        notify_copier_update("skipped", row)

    def _finish(self, row: CopiedPosition, status: str, reason: str) -> None:
        row.status, row.reason = status, reason
        if status == "closed":
            row.closed_at = self.now
            self.result.closed += 1
        else:
            self.result.skipped += 1
        self._commit()
        notify_copier_update("closed" if status == "closed" else "skipped", row)

    # ------------------------------------------------------------------ helpers

    def _new_row(self, ticket: int, symbol: str, side: str, master_volume: Decimal | None) -> CopiedPosition:
        row = CopiedPosition(copy_link_id=self.link.id, master_position_id=ticket, symbol=symbol,
                             side=side, master_volume=master_volume, status="pending", attempts=0)
        db.session.add(row)
        return row

    def _spec(self, symbol: str) -> SymbolSpec | None:
        if symbol not in self._specs:
            self._specs[symbol] = self.client.get_symbol_spec(self.slave_creds, symbol)
        return self._specs[symbol]

    def _commit(self) -> bool:
        try:
            db.session.commit()
            return True
        except IntegrityError:
            # Another process inserted the same (link, master position) first.
            db.session.rollback()
            return False

    def _record(self, status: str, exc: Exception) -> None:
        db.session.rollback()
        self.link.last_run_at = self.now
        self.link.last_run_status = status
        self.link.last_run_error = str(exc)[:500]
        db.session.commit()

    def _fail(self, status: str, exc: Exception) -> CopyResult:
        self._record(status, exc)
        self.result.status = status
        self.result.error = str(exc)[:500]
        log.warning("Copy link %s not run (%s): %s", self.link.id, status, exc)
        return self.result


def run_link(link: CopyLink, client: Mt5Client, *, now: datetime | None = None) -> CopyResult:
    """Reconcile one link. The caller must hold the copier lock.

    Raises Mt5Unavailable when the terminal is down (no link can run then).
    """
    result = _LinkRun(link, client, now or utcnow()).run()
    if any((result.opened, result.closed, result.partially_closed, result.adopted, result.failed)):
        log.info("Copy link %s: %s", link.id, result.to_dict())
    return result


def run_one(link_id: int, client: Mt5Client) -> CopyResult:
    link = get_link(link_id)
    if not _copier_lock.acquire(timeout=5):
        raise Conflict("The trade copier is already running. Try again shortly.")
    try:
        return run_link(link, client)
    finally:
        _copier_lock.release()


def run_all(client: Mt5Client, *, wait: bool = True) -> list[CopyResult]:
    """Reconcile every active link, plus paused links that still have open copies."""
    if not _copier_lock.acquire(timeout=-1 if wait else 1):
        raise Conflict("The trade copier is already running. Try again shortly.")
    try:
        with_live_copies = select(CopiedPosition.copy_link_id).where(
            CopiedPosition.status.in_(LIVE_STATUSES))
        links = db.session.scalars(
            select(CopyLink)
            .where(or_(CopyLink.is_active.is_(True), CopyLink.id.in_(with_live_copies)))
            .order_by(CopyLink.id)
        ).all()
        return [run_link(link, client) for link in links]
    finally:
        _copier_lock.release()
