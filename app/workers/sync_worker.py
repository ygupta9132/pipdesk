"""The periodic job: sync every account's trades from MT5, then charge commissions."""

from __future__ import annotations

import logging
import threading
import time

from flask import Flask

from ..extensions import db
from ..services.commission_service import calculate_commissions
from ..services.mt5 import get_mt5_client
from ..services.mt5.base import Mt5Unavailable
from ..services.trade_sync_service import sync_all

log = logging.getLogger(__name__)


class SyncWorker:
    def __init__(self, app: Flask, interval: float):
        self.app = app
        self.interval = interval

    def run_once(self) -> dict:
        """One full cycle. Safe to run at any time: both steps are idempotent."""
        with self.app.app_context():
            try:
                results = sync_all(get_mt5_client())
            except Mt5Unavailable as exc:
                log.warning("Sync skipped, MT5 unavailable: %s", exc)
                return {"status": "mt5_unavailable", "error": str(exc)}
            finally:
                db.session.remove()
            try:
                created = calculate_commissions()
                return {
                    "status": "ok",
                    "accounts": len(results),
                    "trades_inserted": sum(r.inserted for r in results),
                    "failed_accounts": [r.broker_account_id for r in results if r.status != "ok"],
                    "commissions_created": len(created),
                }
            finally:
                db.session.remove()

    def run(self, stop: threading.Event) -> None:
        log.info("Sync worker started (every %ss)", self.interval)
        while not stop.is_set():
            started = time.monotonic()
            try:
                summary = self.run_once()
                log.info("Sync cycle: %s", summary)
            except Exception:  # noqa: BLE001  one bad cycle must not stop the worker
                log.exception("Sync cycle failed")
            stop.wait(max(0.0, self.interval - (time.monotonic() - started)))
