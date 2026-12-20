"""The real MT5 client, a thin wrapper over the official MetaTrader5 package.

Two facts about that package shape this class:

1. It talks to a terminal running on the same Windows machine, through one global
   connection per process. Two threads must never use it at the same time, so
   every call goes through one lock.
2. A terminal is logged in to one account at a time. Fetching an account's deals,
   or trading on it, is therefore "log in, then act" under a single lock hold, so
   another thread cannot switch the account between the two steps.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime
from decimal import Decimal

from .base import (
    ORDER_FILLING_FOK,
    ORDER_FILLING_IOC,
    ORDER_FILLING_RETURN,
    ORDER_TIME_GTC,
    ORDER_TYPE_BUY,
    ORDER_TYPE_SELL,
    SYMBOL_FILLING_FOK,
    SYMBOL_FILLING_IOC,
    TRADE_ACTION_DEAL,
    TRADE_RETCODE_DONE,
    TRADE_RETCODE_DONE_PARTIAL,
    TRADE_RETCODE_INVALID,
    Credentials,
    Deal,
    Mt5Client,
    Mt5Error,
    Mt5LoginFailed,
    Mt5OrderRejected,
    Mt5Unavailable,
    OrderResult,
    Position,
    SymbolSpec,
    Tick,
    to_decimal,
)

log = logging.getLogger(__name__)

# MetaTrader5.last_error() returns (code, message); 1 means success.
RES_S_OK = 1
# Largest price move, in points, accepted between reading the price and the fill.
DEFAULT_DEVIATION_POINTS = 20


class RealMt5Client(Mt5Client):
    mode = "live"

    def __init__(self, terminal_path: str | None = None, timeout_ms: int = 10_000, module=None,
                 deviation_points: int = DEFAULT_DEVIATION_POINTS):
        if module is None:
            try:
                import MetaTrader5 as module  # noqa: N813  imported lazily: Windows-only
            except ImportError as exc:
                raise Mt5Unavailable(
                    "The MetaTrader5 package is not installed. It exists for Windows only "
                    "(pip install MetaTrader5). Use MT5_MODE=mock elsewhere."
                ) from exc
        self._mt5 = module
        self._path = terminal_path
        self._timeout = timeout_ms
        self._deviation = deviation_points
        self._lock = threading.RLock()
        self._initialized = False
        self._logged_in_as: int | None = None

    # ------------------------------------------------------------------ connection

    def _last_error(self):
        try:
            return self._mt5.last_error()
        except Exception:  # noqa: BLE001
            return None

    def _ensure_initialized(self) -> None:
        if self._initialized:
            return
        if self._path:
            ok = self._mt5.initialize(self._path, timeout=self._timeout)
        else:
            ok = self._mt5.initialize(timeout=self._timeout)
        if not ok:
            raise Mt5Unavailable(f"Cannot connect to the MetaTrader 5 terminal: {self._last_error()}")
        self._initialized = True
        self._logged_in_as = None
        log.info("Connected to the MetaTrader 5 terminal")

    def _reset(self) -> None:
        """Forget the connection, so the next call reconnects from scratch."""
        try:
            self._mt5.shutdown()
        except Exception:  # noqa: BLE001
            pass
        self._initialized = False
        self._logged_in_as = None

    def _login(self, creds: Credentials) -> None:
        if self._logged_in_as == creds.login:
            return
        ok = self._mt5.login(creds.login, password=creds.password, server=creds.server,
                             timeout=self._timeout)
        if not ok:
            self._logged_in_as = None
            raise Mt5LoginFailed(f"Login to account {creds.login} on {creds.server} failed: "
                                 f"{self._last_error()}")
        self._logged_in_as = creds.login

    # ------------------------------------------------------------------ public API

    def fetch_deals(self, creds: Credentials, date_from: datetime, date_to: datetime) -> list[Deal]:
        with self._lock:
            self._ensure_initialized()
            self._login(creds)
            raw = self._mt5.history_deals_get(date_from, date_to)
            if raw is None:
                error = self._last_error()
                if error and error[0] == RES_S_OK:
                    return []          # no deals in the window is not an error
                self._reset()
                raise Mt5Error(f"history_deals_get failed for account {creds.login}: {error}")
            return [self._to_deal(item) for item in raw]

    def get_tick(self, symbol: str) -> Tick | None:
        with self._lock:
            self._ensure_initialized()
            tick = self._mt5.symbol_info_tick(symbol)
            if tick is None and self._mt5.symbol_select(symbol, True):
                # A symbol must be in Market Watch before it has ticks.
                tick = self._mt5.symbol_info_tick(symbol)
            if tick is None:
                return None
            return Tick(symbol=symbol, bid=float(tick.bid), ask=float(tick.ask), time=int(tick.time))

    # ------------------------------------------------------------------ trading

    def get_positions(self, creds: Credentials) -> list[Position]:
        with self._lock:
            self._ensure_initialized()
            self._login(creds)
            raw = self._mt5.positions_get()
            if raw is None:
                error = self._last_error()
                if error and error[0] == RES_S_OK:
                    return []          # no open positions
                self._reset()
                raise Mt5Error(f"positions_get failed for account {creds.login}: {error}")
            return [self._to_position(item) for item in raw]

    def get_symbol_spec(self, creds: Credentials, symbol: str) -> SymbolSpec | None:
        with self._lock:
            self._ensure_initialized()
            self._login(creds)
            info = self._symbol_info(symbol)
            if info is None:
                return None
            return SymbolSpec(symbol=symbol, volume_min=to_decimal(info.volume_min),
                              volume_max=to_decimal(info.volume_max),
                              volume_step=to_decimal(info.volume_step))

    def open_position(self, creds: Credentials, *, symbol: str, side: str, volume: Decimal,
                      magic: int, comment: str) -> OrderResult:
        with self._lock:
            self._ensure_initialized()
            self._login(creds)
            info, tick = self._symbol_info(symbol), self._mt5.symbol_info_tick(symbol)
            if info is None or tick is None:
                raise Mt5OrderRejected(TRADE_RETCODE_INVALID, f"Symbol {symbol} is not available")
            buy = side == "buy"
            return self._send({
                "action": TRADE_ACTION_DEAL,
                "symbol": symbol,
                "volume": float(volume),
                "type": ORDER_TYPE_BUY if buy else ORDER_TYPE_SELL,
                "price": tick.ask if buy else tick.bid,     # buy at the ask, sell at the bid
                "deviation": self._deviation,
                "magic": magic,
                "comment": comment,
                "type_time": ORDER_TIME_GTC,
                "type_filling": self._filling(info),
            })

    def close_position(self, creds: Credentials, position: Position, volume: Decimal, *,
                       magic: int, comment: str) -> OrderResult:
        with self._lock:
            self._ensure_initialized()
            self._login(creds)
            info, tick = self._symbol_info(position.symbol), self._mt5.symbol_info_tick(position.symbol)
            if info is None or tick is None:
                raise Mt5OrderRejected(TRADE_RETCODE_INVALID, f"Symbol {position.symbol} is not available")
            closing_a_buy = position.side == "buy"
            return self._send({
                "action": TRADE_ACTION_DEAL,
                "position": position.ticket,     # closes this position instead of opening a new one
                "symbol": position.symbol,
                "volume": float(volume),
                "type": ORDER_TYPE_SELL if closing_a_buy else ORDER_TYPE_BUY,
                "price": tick.bid if closing_a_buy else tick.ask,
                "deviation": self._deviation,
                "magic": magic,
                "comment": comment,
                "type_time": ORDER_TIME_GTC,
                "type_filling": self._filling(info),
            })

    def _symbol_info(self, symbol: str):
        info = self._mt5.symbol_info(symbol)
        if info is not None and not getattr(info, "visible", True):
            self._mt5.symbol_select(symbol, True)    # trading needs it in Market Watch
        return info

    @staticmethod
    def _filling(info) -> int:
        """The order filling type the symbol accepts. A wrong one is rejected (10030)."""
        mode = int(getattr(info, "filling_mode", 0) or 0)
        if mode & SYMBOL_FILLING_FOK:
            return ORDER_FILLING_FOK
        if mode & SYMBOL_FILLING_IOC:
            return ORDER_FILLING_IOC
        return ORDER_FILLING_RETURN

    def _send(self, request: dict) -> OrderResult:
        result = self._mt5.order_send(request)
        if result is None:
            # The request never reached the trade server (bad structure, no connection).
            error = self._last_error()
            self._reset()
            raise Mt5Error(f"order_send failed: {error}")
        if result.retcode not in (TRADE_RETCODE_DONE, TRADE_RETCODE_DONE_PARTIAL):
            raise Mt5OrderRejected(int(result.retcode), str(getattr(result, "comment", "")))
        return OrderResult(retcode=int(result.retcode), order=int(result.order), deal=int(result.deal),
                           volume=to_decimal(result.volume), price=to_decimal(result.price))

    def status(self) -> dict:
        with self._lock:
            try:
                self._ensure_initialized()
                info = self._mt5.terminal_info()
                return {
                    "mode": self.mode,
                    "connected": bool(info and getattr(info, "connected", False)),
                    "logged_in_as": self._logged_in_as,
                }
            except Mt5Unavailable as exc:
                return {"mode": self.mode, "connected": False, "error": str(exc)}

    def shutdown(self) -> None:
        with self._lock:
            self._reset()

    @staticmethod
    def _to_deal(item) -> Deal:
        return Deal(
            ticket=int(item.ticket),
            order=int(getattr(item, "order", 0)) or None,
            position_id=int(getattr(item, "position_id", 0)) or None,
            symbol=str(getattr(item, "symbol", "")),
            type=int(item.type),
            entry=int(getattr(item, "entry", 0)),
            volume=to_decimal(item.volume),
            price=to_decimal(item.price),
            profit=to_decimal(getattr(item, "profit", 0)),
            commission=to_decimal(getattr(item, "commission", 0)),
            swap=to_decimal(getattr(item, "swap", 0)),
            time=int(item.time),
        )

    @staticmethod
    def _to_position(item) -> Position:
        return Position(
            ticket=int(item.ticket),
            symbol=str(item.symbol),
            type=int(item.type),
            volume=to_decimal(item.volume),
            price_open=to_decimal(item.price_open),
            time=int(item.time),
            magic=int(getattr(item, "magic", 0)),
            comment=str(getattr(item, "comment", "")),
        )
