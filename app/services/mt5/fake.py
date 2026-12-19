"""A simulated MT5 terminal.

Used when MT5_MODE=mock, and by every test. It behaves like the real client from
the outside: deals per account, live-looking ticks, logins that can fail, and a
terminal that can go offline, so each failure path can be exercised without
MetaTrader installed.
"""

from __future__ import annotations

import random
import threading
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from .base import (
    DEAL_ENTRY_IN,
    DEAL_ENTRY_OUT,
    DEAL_TYPE_BALANCE,
    DEAL_TYPE_BUY,
    DEAL_TYPE_SELL,
    Credentials,
    Deal,
    Mt5Client,
    Mt5LoginFailed,
    Mt5Unavailable,
    Tick,
)

BASE_PRICES = {
    "EURUSD": 1.08500,
    "GBPUSD": 1.27000,
    "USDJPY": 151.200,
    "XAUUSD": 2350.00,
    "BTCUSD": 65000.00,
}
DIGITS = {"EURUSD": 5, "GBPUSD": 5, "USDJPY": 3, "XAUUSD": 2, "BTCUSD": 2}
SPREAD = {"EURUSD": 0.00012, "GBPUSD": 0.00015, "USDJPY": 0.012, "XAUUSD": 0.25, "BTCUSD": 12.0}


class FakeMt5Client(Mt5Client):
    mode = "mock"

    def __init__(self, *, auto_seed: bool = True, seed: int = 7):
        self.auto_seed = auto_seed          # give a new account some history on first sync
        self.available = True               # set False to simulate the terminal going down
        self.failing_logins: set[int] = set()
        self._lock = threading.Lock()
        self._deals: dict[int, list[Deal]] = {}
        self._prices = dict(BASE_PRICES)
        self._rng = random.Random(seed)
        self._next_ticket = 100_000

    # ------------------------------------------------------------------ test helpers

    def add_deal(self, login: int, *, symbol: str = "EURUSD", side: str = "buy",
                 entry: int = DEAL_ENTRY_IN, volume: str = "1.00", price: str = "1.08500",
                 profit: str = "0", time: datetime | None = None, ticket: int | None = None,
                 deal_type: int | None = None) -> Deal:
        with self._lock:
            if ticket is None:
                self._next_ticket += 1
                ticket = self._next_ticket
            when = time or datetime.now(timezone.utc)
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            deal = Deal(
                ticket=ticket,
                order=ticket + 500_000,
                position_id=ticket,
                symbol=symbol,
                type=deal_type if deal_type is not None else (DEAL_TYPE_BUY if side == "buy" else DEAL_TYPE_SELL),
                entry=entry,
                volume=Decimal(volume),
                price=Decimal(price),
                profit=Decimal(profit),
                commission=Decimal("0"),
                swap=Decimal("0"),
                time=int(when.timestamp()),
            )
            self._deals.setdefault(login, []).append(deal)
            return deal

    def seed_demo_history(self, login: int, *, now: datetime | None = None) -> None:
        """A deposit plus three round trips over the last few days."""
        now = now or datetime.now(timezone.utc)
        self._deals.setdefault(login, [])
        self.add_deal(login, deal_type=DEAL_TYPE_BALANCE, volume="0", price="0",
                      profit="10000", time=now - timedelta(days=5))
        trips = [("EURUSD", "buy", "1.00", "1.08420", "1.08610", "190.00"),
                 ("XAUUSD", "sell", "0.50", "2361.40", "2352.10", "465.00"),
                 ("GBPUSD", "buy", "0.25", "1.26980", "1.26840", "-35.00")]
        for day, (symbol, side, volume, open_px, close_px, pnl) in enumerate(trips, start=1):
            opened = now - timedelta(days=4 - day, hours=6)
            closed = opened + timedelta(hours=3)
            self.add_deal(login, symbol=symbol, side=side, entry=DEAL_ENTRY_IN,
                          volume=volume, price=open_px, time=opened)
            self.add_deal(login, symbol=symbol, side="sell" if side == "buy" else "buy",
                          entry=DEAL_ENTRY_OUT, volume=volume, price=close_px, profit=pnl,
                          time=closed)

    # ------------------------------------------------------------------ Mt5Client

    def fetch_deals(self, creds: Credentials, date_from: datetime, date_to: datetime) -> list[Deal]:
        if not self.available:
            raise Mt5Unavailable("The simulated MT5 terminal is offline.")
        if creds.login in self.failing_logins:
            raise Mt5LoginFailed(f"Login to account {creds.login} on {creds.server} failed: "
                                 "(-6, 'Terminal: Authorization failed')")
        if self.auto_seed and creds.login not in self._deals:
            self.seed_demo_history(creds.login)
        start, end = date_from.timestamp(), date_to.timestamp()
        with self._lock:
            return [d for d in self._deals.get(creds.login, []) if start <= d.time <= end]

    def get_tick(self, symbol: str) -> Tick | None:
        if not self.available:
            raise Mt5Unavailable("The simulated MT5 terminal is offline.")
        with self._lock:
            if symbol not in self._prices:
                return None
            # A small random walk, so a live chart actually moves.
            mid = self._prices[symbol] * (1 + self._rng.uniform(-0.0003, 0.0003))
            self._prices[symbol] = mid
            digits = DIGITS[symbol]
            half = SPREAD[symbol] / 2
            now = int(datetime.now(timezone.utc).timestamp())
            return Tick(symbol=symbol, bid=round(mid - half, digits), ask=round(mid + half, digits), time=now)

    def status(self) -> dict:
        return {"mode": self.mode, "connected": self.available,
                "symbols": sorted(self._prices)}
