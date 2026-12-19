"""The trade copier's loop: reconcile every copy link every COPIER_INTERVAL_SECONDS."""

from __future__ import annotations

import logging

from ..extensions import db
from ..services.mt5 import get_mt5_client
from ..services.mt5.base import Mt5Unavailable
from ..services.trade_copier import run_all
from .base import PeriodicWorker

log = logging.getLogger(__name__)

_COUNTS = ("opened", "closed", "partially_closed", "adopted", "skipped", "failed")


class CopierWorker(PeriodicWorker):
    name = "Copier worker"

    def run_once(self) -> dict:
        """One pass over every link. Safe to run at any time: a pass is idempotent."""
        with self.app.app_context():
            try:
                results = run_all(get_mt5_client())
            except Mt5Unavailable as exc:
                log.warning("Copier skipped, MT5 unavailable: %s", exc)
                return {"status": "mt5_unavailable", "error": str(exc)}
            finally:
                db.session.remove()
        summary = {"status": "ok", "links": len(results)}
        for name in _COUNTS:
            summary[name] = sum(getattr(r, name) for r in results)
        summary["failed_links"] = [r.copy_link_id for r in results if r.status != "ok"]
        return summary

    def worth_logging(self, summary: dict) -> bool:
        # It runs every few seconds: log the cycles that did something, not the quiet ones.
        return summary.get("status") != "ok" or any(summary.get(name) for name in _COUNTS) \
            or bool(summary.get("failed_links"))
