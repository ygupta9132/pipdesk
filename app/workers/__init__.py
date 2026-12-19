"""Start the long-running background tasks: the market feed and the sync worker."""

from __future__ import annotations

import threading

from flask import Flask

from ..extensions import socketio
from .sync_worker import SyncWorker


def start_background_workers(app: Flask) -> threading.Event:
    """Start both loops and return the event that stops them.

    Called from run.py only, never from create_app, so that `flask db upgrade`
    and the tests do not start background threads.
    """
    stop = threading.Event()
    feed = app.extensions["market_feed"]
    worker = SyncWorker(app, app.config["SYNC_INTERVAL_SECONDS"])
    socketio.start_background_task(feed.run, stop)
    socketio.start_background_task(worker.run, stop)
    return stop
