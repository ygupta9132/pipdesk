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


class Mt5Error(Exception):
    """MT5 refused or failed a request."""


class Mt5Unavailable(Mt5Error):
    """The terminal cannot be reached: not installed, not running, or disconnected."""


class Mt5LoginFailed(Mt5Error):
    """The terminal is up, but it rejected the account's credentials."""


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

    @abstractmethod
    def status(self) -> dict:
        """A small health report for /api/health."""

    def shutdown(self) -> None:
        """Release the terminal connection, if any."""
