"""The MT5 client interface, the data it returns, and its errors.

Everything above this layer depends on Mt5Client, never on the MetaTrader5
package directly. That is what lets the whole app run and be tested against a
simulated terminal (fake.py), and on Linux or macOS where the package does not
exist.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from ...utils.timeutil import from_mt5_time, iso

# Values of the MetaTrader5 package constants, checked against MetaTrader5 5.0.6231.
DEAL_TYPE_BUY = 0
DEAL_TYPE_SELL = 1
DEAL_TYPE_BALANCE = 2
DEAL_TYPE_CREDIT = 3

DEAL_ENTRY_IN = 0
DEAL_ENTRY_OUT = 1
DEAL_ENTRY_INOUT = 2
DEAL_ENTRY_OUT_BY = 3

ENTRY_NAMES = {
    DEAL_ENTRY_IN: "in",
    DEAL_ENTRY_OUT: "out",
    DEAL_ENTRY_INOUT: "inout",
    DEAL_ENTRY_OUT_BY: "out_by",
}
SIDE_NAMES = {DEAL_TYPE_BUY: "buy", DEAL_TYPE_SELL: "sell"}

# Trading (used by the trade copier), also checked against MetaTrader5 5.0.6231.
POSITION_TYPE_BUY = 0
POSITION_TYPE_SELL = 1
ORDER_TYPE_BUY = 0
ORDER_TYPE_SELL = 1
TRADE_ACTION_DEAL = 1          # a market order
ORDER_TIME_GTC = 0
ORDER_FILLING_FOK = 0
ORDER_FILLING_IOC = 1
ORDER_FILLING_RETURN = 2
# Bit flags of symbol_info().filling_mode. MQL5 calls them SYMBOL_FILLING_FOK and
# SYMBOL_FILLING_IOC; the Python package does not export them.
SYMBOL_FILLING_FOK = 1
SYMBOL_FILLING_IOC = 2

TRADE_RETCODE_DONE = 10009
TRADE_RETCODE_DONE_PARTIAL = 10010
TRADE_RETCODE_INVALID = 10013
TRADE_RETCODE_INVALID_VOLUME = 10014
TRADE_RETCODE_MARKET_CLOSED = 10018
TRADE_RETCODE_POSITION_CLOSED = 10036


class Mt5Error(Exception):
    """MT5 refused or failed a request."""


class Mt5Unavailable(Mt5Error):
    """The terminal cannot be reached: not installed, not running, or disconnected."""


class Mt5LoginFailed(Mt5Error):
    """The terminal is up, but it rejected the account's credentials."""


class Mt5OrderRejected(Mt5Error):
    """The trade server refused an order: no money, market closed, bad volume..."""

    def __init__(self, retcode: int, message: str):
        super().__init__(f"Order rejected ({retcode}): {message}")
        self.retcode = retcode


@dataclass(frozen=True)
class Credentials:
    login: int
    password: str = field(repr=False)   # keep the password out of logs and tracebacks
    server: str


@dataclass(frozen=True)
class Deal:
    ticket: int
    order: int | None
    position_id: int | None
    symbol: str
    type: int
    entry: int
    volume: Decimal
    price: Decimal
    profit: Decimal
    commission: Decimal
    swap: Decimal
    time: int  # seconds since 1970, on the broker server's clock

    @property
    def side(self) -> str | None:
        """'buy' or 'sell', or None for balance, credit and other non-trade deals."""
        return SIDE_NAMES.get(self.type)

    @property
    def entry_name(self) -> str:
        return ENTRY_NAMES.get(self.entry, "unknown")


@dataclass(frozen=True)
class Tick:
    symbol: str
    bid: float
    ask: float
    time: int


@dataclass(frozen=True)
class Position:
    """An open position on an account."""

    ticket: int
    symbol: str
    type: int
    volume: Decimal
    price_open: Decimal
    time: int          # when it was opened, seconds since 1970 on the broker server's clock
    magic: int         # set by whoever opened it; the copier marks its own positions with it
    comment: str

    @property
    def side(self) -> str:
        return "buy" if self.type == POSITION_TYPE_BUY else "sell"

    def to_dict(self, server_utc_offset_hours: int = 0) -> dict:
        return {
            "ticket": self.ticket,
            "symbol": self.symbol,
            "side": self.side,
            "volume": format_lots(self.volume),
            "price_open": str(self.price_open),
            "opened_at": iso(from_mt5_time(self.time, server_utc_offset_hours)),
            "magic": self.magic,
            "comment": self.comment,
        }


@dataclass(frozen=True)
class SymbolSpec:
    """The volumes a symbol accepts on a server, for example 0.01 to 100 in steps of 0.01."""

    symbol: str
    volume_min: Decimal
    volume_max: Decimal
    volume_step: Decimal


@dataclass(frozen=True)
class OrderResult:
    retcode: int
    order: int       # the order ticket; for an opening order, normally the new position's ticket
    deal: int
    volume: Decimal
    price: Decimal


def format_lots(volume: Decimal) -> str:
    """Volumes as the rest of the API shows them: two decimals, "0.60" not "0.6"."""
    return str(Decimal(volume).quantize(Decimal("0.01")))


def to_decimal(value) -> Decimal:
    """MT5 returns floats. str() first gives the short form: 0.1 -> Decimal('0.1')."""
    return Decimal(str(value if value is not None else 0))


class Mt5Client(ABC):
    mode: str = "unknown"

    @abstractmethod
    def fetch_deals(self, creds: Credentials, date_from: datetime, date_to: datetime) -> list[Deal]:
        """Log in as `creds` and return its deals in the window, as one atomic step."""

    @abstractmethod
    def get_tick(self, symbol: str) -> Tick | None:
        """Latest price for a symbol, or None if the symbol does not exist."""

    # Trading. Each call logs in as `creds` and acts as one atomic step, like fetch_deals.

    @abstractmethod
    def get_positions(self, creds: Credentials) -> list[Position]:
        """The account's open positions."""

    @abstractmethod
    def get_symbol_spec(self, creds: Credentials, symbol: str) -> SymbolSpec | None:
        """Volume limits for a symbol on the account's server, or None if it has no such symbol."""

    @abstractmethod
    def open_position(self, creds: Credentials, *, symbol: str, side: str, volume: Decimal,
                      magic: int, comment: str) -> OrderResult:
        """Open a market position. Raises Mt5OrderRejected if the server refuses it."""

    @abstractmethod
    def close_position(self, creds: Credentials, position: Position, volume: Decimal, *,
                       magic: int, comment: str) -> OrderResult:
        """Close `volume` lots of a position: all of it, or part of it."""

    @abstractmethod
    def status(self) -> dict:
        """A small health report for /api/health."""

    def shutdown(self) -> None:
        """Release the terminal connection, if any."""
