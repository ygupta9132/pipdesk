"""The periodic job: sync every account's trades from MT5, then charge commissions."""

from __future__ import annotations

import logging

from ..extensions import db
from ..services.commission_service import calculate_commissions
from ..services.mt5 import get_mt5_client
from ..services.mt5.base import Mt5Unavailable
from ..services.trade_sync_service import sync_all
from .base import PeriodicWorker

log = logging.getLogger(__name__)


class SyncWorker(PeriodicWorker):
    name = "Sync worker"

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
