"""The real MT5 client, a thin wrapper over the official MetaTrader5 package.

Two facts about that package shape this class:

1. It talks to a terminal running on the same Windows machine, through one global
   connection per process. Two threads must never use it at the same time, so
   every call goes through one lock.
2. A terminal is logged in to one account at a time. Fetching an account's deals
   is therefore "log in, then read" under a single lock hold, so another thread
   cannot switch the account between the two steps.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime

from .base import Credentials, Deal, Mt5Client, Mt5Error, Mt5LoginFailed, Mt5Unavailable, Tick, to_decimal

log = logging.getLogger(__name__)

# MetaTrader5.last_error() returns (code, message); 1 means success.
RES_S_OK = 1


class RealMt5Client(Mt5Client):
    mode = "live"

    def __init__(self, terminal_path: str | None = None, timeout_ms: int = 10_000, module=None):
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
