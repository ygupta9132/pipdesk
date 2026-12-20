"""The loop every background worker shares: run a cycle, wait, repeat, until stopped."""

from __future__ import annotations

import logging
import threading
import time

from flask import Flask

log = logging.getLogger(__name__)


class PeriodicWorker:
    name = "worker"

    def __init__(self, app: Flask, interval: float):
        self.app = app
        self.interval = interval

    def run_once(self) -> dict:
        raise NotImplementedError

    def worth_logging(self, summary: dict) -> bool:
        """Whether a cycle's summary goes to the log at INFO level."""
        return True

    def run(self, stop: threading.Event) -> None:
        log.info("%s started (every %ss)", self.name, self.interval)
        while not stop.is_set():
            started = time.monotonic()
            try:
                summary = self.run_once()
                if self.worth_logging(summary):
                    log.info("%s cycle: %s", self.name, summary)
            except Exception:  # noqa: BLE001  one bad cycle must not stop the worker
                log.exception("%s cycle failed", self.name)
            # A steady cadence: wait for what is left of the interval.
            stop.wait(max(0.0, self.interval - (time.monotonic() - started)))
