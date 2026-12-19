"""Live market data: who is subscribed to what, and the 1-second broadcaster.

One loop reads each subscribed symbol's price once per interval and emits it to
that symbol's Socket.IO room. It does not poll per client, so 1,000 clients
watching EURUSD cost one MT5 read per second, not 1,000.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from datetime import datetime, timezone

from ..services.mt5.base import Mt5Client, Mt5Error

log = logging.getLogger(__name__)

SYMBOL_PATTERN = re.compile(r"^[A-Za-z0-9._#\-]{1,32}$")


def symbol_room(symbol: str) -> str:
    return f"symbol:{symbol}"


class SubscriptionError(ValueError):
    pass


class MarketFeed:
    def __init__(self, socketio, client: Mt5Client, *, interval: float = 1.0, max_symbols: int = 20):
        self._socketio = socketio
        self._client = client
        self.interval = interval
        self.max_symbols = max_symbols
        self._lock = threading.Lock()
        self._by_client: dict[str, set[str]] = {}
        self._failing = False

    # ------------------------------------------------------------------ subscriptions

    def validate(self, symbols) -> list[str]:
        if isinstance(symbols, str):
            symbols = [symbols]
        if not isinstance(symbols, list) or not symbols:
            raise SubscriptionError("Send {\"symbols\": [\"EURUSD\", ...]} with at least one symbol.")
        cleaned = []
        for raw in symbols:
            if not isinstance(raw, str) or not SYMBOL_PATTERN.match(raw.strip()):
                raise SubscriptionError(f"Invalid symbol: {raw!r}")
            symbol = raw.strip()
            if symbol not in cleaned:
                cleaned.append(symbol)
        return cleaned

    def subscribe(self, sid: str, symbols: list[str]) -> list[str]:
        with self._lock:
            current = self._by_client.setdefault(sid, set())
            if len(current | set(symbols)) > self.max_symbols:
                raise SubscriptionError(f"At most {self.max_symbols} symbols per connection.")
            current.update(symbols)
            return sorted(current)

    def unsubscribe(self, sid: str, symbols: list[str] | None = None) -> list[str]:
        with self._lock:
            current = self._by_client.get(sid, set())
            if symbols is None:
                current.clear()
            else:
                current.difference_update(symbols)
            return sorted(current)

    def remove_client(self, sid: str) -> None:
        with self._lock:
            self._by_client.pop(sid, None)

    def subscriptions(self, sid: str) -> list[str]:
        with self._lock:
            return sorted(self._by_client.get(sid, set()))

    def active_symbols(self) -> list[str]:
        with self._lock:
            return sorted(set().union(*self._by_client.values())) if self._by_client else []

    # ------------------------------------------------------------------ broadcasting

    def snapshot(self, symbol: str) -> dict | None:
        tick = self._client.get_tick(symbol)
        if tick is None:
            return None
        return {
            "symbol": symbol,
            "bid": tick.bid,
            "ask": tick.ask,
            "spread": round(tick.ask - tick.bid, 8),
            "time": datetime.fromtimestamp(tick.time, tz=timezone.utc).isoformat().replace("+00:00", "Z"),
        }

    def tick_once(self) -> int:
        """Read and emit one price per subscribed symbol. Returns how many were sent."""
        sent = 0
        for symbol in self.active_symbols():
            try:
                data = self.snapshot(symbol)
            except Mt5Error as exc:
                if not self._failing:          # log the start of an outage once, not every second
                    log.warning("Market data unavailable: %s", exc)
                self._failing = True
                self._socketio.emit("market_data_error", {"symbol": symbol, "error": str(exc)},
                                    to=symbol_room(symbol))
                continue
            if self._failing:
                log.info("Market data recovered")
                self._failing = False
            if data is not None:
                self._socketio.emit("market_data", data, to=symbol_room(symbol))
                sent += 1
        return sent

    def run(self, stop: threading.Event) -> None:
        log.info("Market feed started (every %.1fs)", self.interval)
        while not stop.is_set():
            started = time.monotonic()
            try:
                self.tick_once()
            except Exception:  # noqa: BLE001  the loop must survive anything
                log.exception("Market feed tick failed")
            # Keep a steady cadence: sleep for what is left of the interval.
            stop.wait(max(0.0, self.interval - (time.monotonic() - started)))
