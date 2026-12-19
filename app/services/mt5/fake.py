"""A simulated MT5 terminal.

Used when MT5_MODE=mock, and by every test. It behaves like the real client from
the outside: deals and open positions per account, live-looking ticks, orders
that fill or get rejected, logins that can fail, and a terminal that can go
offline, so each failure path can be exercised without MetaTrader installed.

Trading here works like on a real account: opening or closing a position also
records the deal, so the trade sync picks copied trades up like any others.
"""

from __future__ import annotations

import random
import threading
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

from .base import (
    DEAL_ENTRY_IN,
    DEAL_ENTRY_OUT,
    DEAL_TYPE_BALANCE,
    DEAL_TYPE_BUY,
    DEAL_TYPE_SELL,
    POSITION_TYPE_BUY,
    POSITION_TYPE_SELL,
    TRADE_RETCODE_DONE,
    TRADE_RETCODE_INVALID,
    TRADE_RETCODE_INVALID_VOLUME,
    TRADE_RETCODE_MARKET_CLOSED,
    TRADE_RETCODE_POSITION_CLOSED,
    Credentials,
    Deal,
    Mt5Client,
    Mt5LoginFailed,
    Mt5OrderRejected,
    Mt5Unavailable,
    OrderResult,
    Position,
    SymbolSpec,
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
CONTRACT_SIZE = {"EURUSD": 100_000, "GBPUSD": 100_000, "USDJPY": 100_000, "XAUUSD": 100, "BTCUSD": 1}
DEFAULT_SPEC = (Decimal("0.01"), Decimal("100"), Decimal("0.01"))   # min, max, step


class FakeMt5Client(Mt5Client):
    mode = "mock"

    def __init__(self, *, auto_seed: bool = True, seed: int = 7):
        self.auto_seed = auto_seed          # give a new account some history on first sync
        self.available = True               # set False to simulate the terminal going down
        self.failing_logins: set[int] = set()
        self.rejecting_orders: set[int] = set()   # logins whose orders are refused (market closed)
        self.symbol_specs: dict[str, SymbolSpec] = {}   # overrides DEFAULT_SPEC per symbol
        self._lock = threading.RLock()
        self._deals: dict[int, list[Deal]] = {}
        self._positions: dict[int, dict[int, Position]] = {}
        self._prices = dict(BASE_PRICES)
        self._rng = random.Random(seed)
        self._next_ticket = 100_000

    # ------------------------------------------------------------------ test helpers

    def _new_ticket(self) -> int:
        with self._lock:
            self._next_ticket += 1
            return self._next_ticket

    def add_deal(self, login: int, *, symbol: str = "EURUSD", side: str = "buy",
                 entry: int = DEAL_ENTRY_IN, volume: str = "1.00", price: str = "1.08500",
                 profit: str = "0", time: datetime | None = None, ticket: int | None = None,
                 deal_type: int | None = None, position_id: int | None = None) -> Deal:
        with self._lock:
            ticket = ticket if ticket is not None else self._new_ticket()
            when = time or datetime.now(timezone.utc)
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            deal = Deal(
                ticket=ticket,
                order=ticket + 500_000,
                position_id=position_id if position_id is not None else ticket,
                symbol=symbol,
                type=deal_type if deal_type is not None else (DEAL_TYPE_BUY if side == "buy" else DEAL_TYPE_SELL),
                entry=entry,
                volume=Decimal(str(volume)),
                price=Decimal(str(price)),
                profit=Decimal(str(profit)),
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

    def place(self, login: int, *, symbol: str = "EURUSD", side: str = "buy", volume: str = "1.00",
              time: datetime | None = None, magic: int = 0, comment: str = "") -> Position:
        """A trader opening a position by hand (tests and the simulator endpoints)."""
        result = self._open(login, symbol=symbol, side=side, volume=Decimal(str(volume)),
                            magic=magic, comment=comment, time=time)
        with self._lock:
            return self._positions[login][result.order]

    def positions(self, login: int) -> list[Position]:
        with self._lock:
            return sorted(self._positions.get(login, {}).values(), key=lambda p: p.ticket)

    def close(self, login: int, ticket: int, volume: str | None = None) -> OrderResult:
        """A trader closing a position by hand: all of it, or `volume` lots."""
        with self._lock:
            position = self._positions.get(login, {}).get(ticket)
            if position is None:
                raise Mt5OrderRejected(TRADE_RETCODE_POSITION_CLOSED, "Position not found")
            amount = Decimal(str(volume)) if volume is not None else position.volume
            return self._close(login, position, amount, magic=0, comment="")

    # ------------------------------------------------------------------ internals

    def _connect(self, creds: Credentials) -> None:
        if not self.available:
            raise Mt5Unavailable("The simulated MT5 terminal is offline.")
        if creds.login in self.failing_logins:
            raise Mt5LoginFailed(f"Login to account {creds.login} on {creds.server} failed: "
                                 "(-6, 'Terminal: Authorization failed')")

    def _quote(self, symbol: str) -> tuple[Decimal, Decimal]:
        mid, half, digits = self._prices[symbol], SPREAD[symbol] / 2, DIGITS[symbol]
        return Decimal(str(round(mid - half, digits))), Decimal(str(round(mid + half, digits)))

    def _spec(self, symbol: str) -> SymbolSpec:
        return self.symbol_specs.get(symbol) or SymbolSpec(symbol, *DEFAULT_SPEC)

    def _check_volume(self, symbol: str, volume: Decimal) -> None:
        spec = self._spec(symbol)
        on_step = (volume / spec.volume_step) == (volume / spec.volume_step).to_integral_value()
        if not (spec.volume_min <= volume <= spec.volume_max) or not on_step:
            raise Mt5OrderRejected(TRADE_RETCODE_INVALID_VOLUME, "Invalid volume")

    def _open(self, login: int, *, symbol: str, side: str, volume: Decimal, magic: int,
              comment: str, time: datetime | None = None) -> OrderResult:
        with self._lock:
            if symbol not in self._prices:
                raise Mt5OrderRejected(TRADE_RETCODE_INVALID, f"Unknown symbol {symbol}")
            self._check_volume(symbol, volume)
            bid, ask = self._quote(symbol)
            price = ask if side == "buy" else bid
            when = time or datetime.now(timezone.utc)
            ticket = self._new_ticket()      # like MT5: the opening order's ticket is the position's
            self._positions.setdefault(login, {})[ticket] = Position(
                ticket=ticket, symbol=symbol,
                type=POSITION_TYPE_BUY if side == "buy" else POSITION_TYPE_SELL,
                volume=volume, price_open=price, time=int(when.timestamp()),
                magic=magic, comment=comment,
            )
            deal = self.add_deal(login, symbol=symbol, side=side, entry=DEAL_ENTRY_IN,
                                 volume=str(volume), price=str(price), time=when, position_id=ticket)
            return OrderResult(retcode=TRADE_RETCODE_DONE, order=ticket, deal=deal.ticket,
                               volume=volume, price=price)

    def _close(self, login: int, position: Position, volume: Decimal, *, magic: int,
               comment: str) -> OrderResult:
        with self._lock:
            held = self._positions.get(login, {}).get(position.ticket)
            if held is None:
                raise Mt5OrderRejected(TRADE_RETCODE_POSITION_CLOSED, "Position already closed")
            if volume <= 0 or volume > held.volume:
                raise Mt5OrderRejected(TRADE_RETCODE_INVALID_VOLUME, "Invalid volume")
            bid, ask = self._quote(held.symbol)
            price = bid if held.side == "buy" else ask
            move = (price - held.price_open) if held.side == "buy" else (held.price_open - price)
            profit = move * CONTRACT_SIZE[held.symbol] * volume
            if held.symbol == "USDJPY":
                profit = profit / price       # the profit is in yen; show it in dollars
            remaining = held.volume - volume
            if remaining == 0:
                del self._positions[login][held.ticket]
            else:
                self._positions[login][held.ticket] = replace(held, volume=remaining)
            deal = self.add_deal(login, symbol=held.symbol, side="sell" if held.side == "buy" else "buy",
                                 entry=DEAL_ENTRY_OUT, volume=str(volume), price=str(price),
                                 profit=str(profit.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
                                 position_id=held.ticket)
            return OrderResult(retcode=TRADE_RETCODE_DONE, order=self._new_ticket(), deal=deal.ticket,
                               volume=volume, price=price)

    # ------------------------------------------------------------------ Mt5Client

    def fetch_deals(self, creds: Credentials, date_from: datetime, date_to: datetime) -> list[Deal]:
        self._connect(creds)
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

    def get_positions(self, creds: Credentials) -> list[Position]:
        self._connect(creds)
        return self.positions(creds.login)

    def get_symbol_spec(self, creds: Credentials, symbol: str) -> SymbolSpec | None:
        self._connect(creds)
        return self._spec(symbol) if symbol in self._prices else None

    def open_position(self, creds: Credentials, *, symbol: str, side: str, volume: Decimal,
                      magic: int, comment: str) -> OrderResult:
        self._connect(creds)
        if creds.login in self.rejecting_orders:
            raise Mt5OrderRejected(TRADE_RETCODE_MARKET_CLOSED, "Market closed")
        return self._open(creds.login, symbol=symbol, side=side, volume=Decimal(volume),
                          magic=magic, comment=comment)

    def close_position(self, creds: Credentials, position: Position, volume: Decimal, *,
                       magic: int, comment: str) -> OrderResult:
        self._connect(creds)
        if creds.login in self.rejecting_orders:
            raise Mt5OrderRejected(TRADE_RETCODE_MARKET_CLOSED, "Market closed")
        return self._close(creds.login, position, Decimal(volume), magic=magic, comment=comment)

    def status(self) -> dict:
        return {"mode": self.mode, "connected": self.available,
                "symbols": sorted(self._prices)}
